"""Modulo "Aggiungi movimento" nella barra laterale: chiaro e a prova di errore.

- niente campi "oppure nuovo …" sempre visibili: categoria/conto nuovi solo se
  scelti esplicitamente (e un nome già esistente con maiuscole diverse viene riusato);
- l'importo parte vuoto: non si salva per sbaglio uno zero o il valore precedente;
- prima di salvare mostra il riepilogo e blocca i casi sospetti (doppione, importo
  fuori scala per la categoria) finché non li confermi;
- gira in un fragment: cambiare un campo non ricarica tutta la pagina.
"""
import datetime
import pandas as pd
import streamlit as st

AUTO = "Automatica (regole)"
NEW_CAT = "+ Nuova categoria…"
NEW_ACC = "+ Nuovo conto…"
NEC = {"Automatica": None, "Necessità": "Need", "Desiderio": "Want"}
TECH_CATEGORIES = {'Trasferimento', 'Adjustment', 'Variazione investimenti', 'Non registrate'}
KEYS = ['qa_kind', 'qa_amt', 'qa_date', 'qa_cat', 'qa_cat_new', 'qa_tags', 'qa_tag_new', 'qa_acc', 'qa_acc_new',
        'qa_desc', 'qa_nec', 'qa_dup_ok', 'qa_big_ok']


def match_existing(name, existing):
    """Nome già esistente ignorando maiuscole/spazi → quello esistente, altrimenti il nome pulito."""
    clean = ' '.join(str(name or '').split())
    for e in existing:
        if e.strip().lower() == clean.lower():
            return e
    return clean


def clean_tag(t):
    return str(t or '').strip().lstrip('#').strip().lower().replace(' ', '')


def check_entry(amount, date, category, typical=None, today=None):
    """Problemi bloccanti e avvisi da confermare. Ritorna (errori, sospetti)."""
    today = today or datetime.date.today()
    errors, suspicious = [], []
    if amount is None or amount <= 0:
        errors.append("Inserisci un importo maggiore di zero.")
    if category == '':
        errors.append("Scrivi il nome della nuova categoria.")
    if amount and typical and amount > max(5 * typical, 100):
        suspicious.append(f"€{amount:,.2f} è molto più del solito per {category} (di solito ~€{typical:,.0f}): "
                          f"virgola al posto giusto?")
    elif amount and not typical and amount >= 1000:
        suspicious.append(f"Importo alto (€{amount:,.2f}): virgola al posto giusto?")
    if date and (date - today).days > 31:
        suspicious.append(f"La data {date:%d/%m/%Y} è tra più di un mese.")
    if date and (today - date).days > 365:
        suspicious.append(f"La data {date:%d/%m/%Y} è di più di un anno fa.")
    return errors, suspicious


def _typical(dm, category, ttype):
    if not category or category in (AUTO, NEW_CAT):
        return None
    try:
        v = dm.con.execute("""SELECT median(abs(amount)) FROM transactions
                              WHERE category = ? AND type = ? AND date >= current_date - INTERVAL 365 DAY""",
                           [category, ttype]).fetchone()[0]
        return float(v) if v else None
    except Exception:
        return None


def _is_duplicate(dm, date, amount, account, ttype):
    signed = -abs(amount) if ttype == 'Expense' else abs(amount)
    try:
        return dm.con.execute("SELECT count(*) FROM transactions WHERE date = ? AND round(amount, 2) = ? "
                              "AND account = ?", [date, round(signed, 2), account]).fetchone()[0] > 0
    except Exception:
        return False


def _reset():
    for k in KEYS:
        st.session_state.pop(k, None)


def _apply_shortcut(category, tag, amount):
    _reset()
    st.session_state['qa_cat'] = category
    st.session_state['qa_tags'] = [tag]
    st.session_state['qa_amt'] = round(float(amount), 2) if amount else None


@st.fragment
def render_quick_add(dm):
    main = dm.get_main_wallet()
    accounts = dm.get_unique_accounts(include_archived=False)
    cats = [c for c in dm.get_unique_categories() if c not in TECH_CATEGORIES]
    tags = dm.get_unique_tags()
    try:
        tags = sorted(set(tags) | {t['tag'] for t in dm.rules_engine.rules.get('tags', [])})
    except Exception:
        tags = sorted(set(tags))

    apply_pending_reset()
    # valori iniziali via session_state (così le scorciatoie possono cambiarli senza conflitti)
    for k, v in (('qa_kind', "Spesa"), ('qa_amt', None), ('qa_nec', "Automatica")):
        st.session_state.setdefault(k, v)

    combos = dm.get_frequent_combos(6)
    if not combos.empty:
        st.caption("Scorciatoie: compilano categoria, tag e importo tipico")
        cc = st.columns(2)
        for i, c in combos.reset_index(drop=True).iterrows():
            cc[i % 2].button(f"{c['category']} #{c['tag']}", key=f"qa_chip_{i}", width='stretch',
                             on_click=_apply_shortcut, args=(str(c['category']), str(c['tag']), c['amt']),
                             help=f"importo tipico €{float(c['amt'] or 0):,.2f}")

    kind = st.radio("Tipo", ["Spesa", "Entrata"], key='qa_kind', horizontal=True,
                                label_visibility="collapsed") or "Spesa"
    ttype = 'Expense' if kind == "Spesa" else 'Income'
    c1, c2 = st.columns(2)
    amount = c1.number_input("Importo €", min_value=0.0, step=1.0, format="%.2f",
                             placeholder="0,00", key='qa_amt')
    date = c2.date_input("Data", datetime.date.today(), key='qa_date', format="DD/MM/YYYY")

    cat_opts = [AUTO] + cats + [NEW_CAT]
    if st.session_state.get('qa_cat') not in cat_opts:
        st.session_state.pop('qa_cat', None)
    cat_sel = st.selectbox("Categoria", cat_opts, key='qa_cat')
    if cat_sel == NEW_CAT:
        category = match_existing(st.text_input("Nome nuova categoria", key='qa_cat_new'), cats)
        if category and category in cats:
            st.caption(f"Esiste già: uso **{category}**.")
    else:
        category = None if cat_sel == AUTO else cat_sel

    if 'qa_tags' in st.session_state:
        st.session_state['qa_tags'] = [t for t in st.session_state['qa_tags'] if t in tags]
    tag_sel = st.multiselect("Tag", tags, key='qa_tags', placeholder="nessuno")
    new_tag = clean_tag(st.text_input("Nuovo tag", key='qa_tag_new', placeholder="opzionale, es. vacanze"))
    final_tags = list(tag_sel) + ([new_tag] if new_tag and new_tag not in tag_sel else [])

    acc_opts = sorted(accounts, key=lambda a: a != (st.session_state.get('last_wallet') or main)) + [NEW_ACC]
    if st.session_state.get('qa_acc') not in acc_opts:
        st.session_state.pop('qa_acc', None)
    acc_sel = st.selectbox("Conto", acc_opts, key='qa_acc',
                           format_func=lambda a: f"{a} (principale)" if a == main else a)
    if acc_sel == NEW_ACC:
        account = match_existing(st.text_input("Nome nuovo conto", key='qa_acc_new'), accounts)
        if account and account not in accounts:
            st.warning(f"Verrà creato il conto **{account}**: comparirà nei saldi.")
    else:
        account = acc_sel

    desc = st.text_input("Descrizione", key='qa_desc', placeholder="opzionale, es. Coop")
    nec = st.radio("Necessità", list(NEC), key='qa_nec', horizontal=True) or "Automatica"

    errors, suspicious = check_entry(amount, date, '' if cat_sel == NEW_CAT and not category else
                                     (category or 'questa categoria'), _typical(dm, category, ttype))
    if acc_sel == NEW_ACC and not account:
        errors.append("Scrivi il nome del nuovo conto.")
    ok = not errors
    if ok and _is_duplicate(dm, date, amount, account, ttype):
        st.warning(f"C'è già un movimento di €{amount:,.2f} il {date:%d/%m} su {account}.")
        ok = st.checkbox("È un altro movimento, salva lo stesso", key='qa_dup_ok')
    for s in suspicious:
        st.warning(s)
    if ok and suspicious:
        ok = st.checkbox("Ho controllato, è giusto", key='qa_big_ok')

    if amount:
        what = category or "categoria dalle regole"
        st.info(f"**{kind} di €{amount:,.2f}** il {date:%d/%m/%Y} su **{account or '?'}** · {what}"
                + ("".join(f" #{t}" for t in final_tags)) + (f" · {desc}" if desc else ""))
    elif errors:
        st.caption(errors[0])

    if st.button("Aggiungi", type="primary", width='stretch', disabled=not ok, key='qa_go'):
        try:
            dm.add_transaction(date=pd.to_datetime(date).date(), amount=amount, ttype=ttype,
                               category=category or 'Generale', account=account, description=desc,
                               tags=final_tags, necessity=NEC[nec])
        except Exception as e:
            st.error(f"Errore: {e}")
            return
        st.session_state['last_wallet'] = account
        st.toast(f"{kind} aggiunta: €{amount:,.2f} su {account}")
        _reset_after_save()
        st.rerun()   # tutta l'app: saldi e liste si aggiornano, il modulo riparte vuoto


def _reset_after_save():
    # I widget sono già stati disegnati in questo giro: si azzera al prossimo
    st.session_state['qa_reset_pending'] = True


def apply_pending_reset():
    """Da chiamare prima di disegnare il modulo: azzera i campi dopo un salvataggio."""
    if st.session_state.pop('qa_reset_pending', None):
        _reset()
