import streamlit as st
import os
import pandas as pd
from datetime import datetime
from src.data_manager import DataManager
from src.ui.dashboard import render_dashboard
from src.ui.importer import render_importer
from src.ui.transactions import render_transactions
from src.ui.analysis import render_analysis
from src.ui.settings import render_settings
from src.ui.recurring import render_recurring
from src.ui.split import render_split
from src.ui.tag_manager import render_tag_manager
from src.ui.payslips import render_payslips
from src.ui.account_closing import render_account_closing
from src.ui.investments import render_investments
from src.ui.quick_entry import render_quick_entry
from src.ui.quick_add import render_quick_add
from src.ui.styling import apply_custom_styles

st.set_page_config(page_title="Finance Dashboard", layout="wide", page_icon="💸")

# Apply Aesthetics
apply_custom_styles()

# Initialize DataManager
if 'data_manager' not in st.session_state:
    st.session_state.data_manager = DataManager()

dm = st.session_state.data_manager

# Genera automaticamente le ricorrenti dovute (una volta per sessione)
if 'recurring_autogen' not in st.session_state:
    try:
        _gen = dm.process_recurring()
        st.session_state['recurring_autogen_count'] = int(_gen or 0)
    except Exception:
        st.session_state['recurring_autogen_count'] = 0
    st.session_state['recurring_autogen'] = True

# Spese inviate dal telefono (pagina rapida /quick): la coda su file viene
# travasata qui, perche' solo questo processo puo' scrivere su DuckDB.
if 'inbox_drained' not in st.session_state:
    try:
        st.session_state['inbox_count'] = int(dm.drain_inbox() or 0)
    except Exception:
        st.session_state['inbox_count'] = 0
    st.session_state['inbox_drained'] = True

# Backup automatico giornaliero (una volta per sessione)
if 'auto_backup_done' not in st.session_state:
    try:
        dm.auto_backup()
    except Exception:
        pass
    st.session_state['auto_backup_done'] = True

# Sidebar Navigation
st.sidebar.title("💰 Finance App")

if st.session_state.get('recurring_autogen_count'):
    st.sidebar.success(f"🔁 Generate {st.session_state['recurring_autogen_count']} ricorrenti dovute.")
    st.session_state['recurring_autogen_count'] = 0

if st.session_state.get('inbox_count'):
    st.sidebar.success(f"📱 Importate {st.session_state['inbox_count']} spese dal telefono.")
    st.session_state['inbox_count'] = 0

# Alert ricorrenti/bollette in arrivo (prossimi 7 giorni)
try:
    from datetime import date as _date, timedelta as _td
    _upc = dm.get_projected_recurring(_date.today() + _td(days=7))
    if _upc is not None and not _upc.empty:
        _due = _upc[_upc['amount'] < 0]
        if not _due.empty:
            st.sidebar.warning(f"⏰ {len(_due)} spese ricorrenti in arrivo (7gg): €{_due['amount'].abs().sum():,.0f}")
except Exception:
    pass

# Global Search — overrides page to Transactions
global_search = st.sidebar.text_input("🔍 Cerca", placeholder="Cerca transazioni...")
if global_search:
    st.session_state['global_search'] = global_search
elif 'global_search' not in st.session_state:
    st.session_state['global_search'] = ''

page = st.sidebar.radio("Sezione", ["Home", "Inserisci", "Movimenti", "Ricorrenti", "Spese condivise", "Analisi", "Investimenti", "Buste Paga", "Chiusura conti", "Tag", "Importa", "Impostazioni"])

# If there's an active search, force Transactions page
if global_search:
    page = "Transactions"

st.sidebar.divider()

# Recupero manuale: utile se hai appena inserito dal telefono con il dashboard aperto
if st.sidebar.button("📱 Sincronizza spese dal telefono", use_container_width=True):
    try:
        _n = dm.drain_inbox()
        st.toast(f"Importate {_n} spese dal telefono." if _n else "Nessuna spesa in coda.",
                 icon="📱")
        if _n:
            st.rerun()
    except Exception as e:
        st.sidebar.error(f"Errore inbox: {e}")

# ── Aggiungi movimento (modulo rapido) ──────────────────────────────────
with st.sidebar.expander("Aggiungi movimento", expanded=False):
    render_quick_add(dm)
    st.caption("Più movimenti insieme: pagina **Inserisci**.")

st.sidebar.divider()

# Trasferimento tra conti
with st.sidebar.expander("🔄 Trasferimento tra conti", expanded=False):
    _tf_accs = dm.get_unique_accounts(include_archived=False)
    if len(_tf_accs) >= 2:
        with st.form("transfer_form", clear_on_submit=True):
            tf_from = st.selectbox("Da", _tf_accs, key='tf_from')
            tf_to = st.selectbox("A", _tf_accs, index=1, key='tf_to')
            tf_amount = st.number_input("Importo €", min_value=0.0, step=0.01, format="%.2f", key='tf_amt')
            tf_date = st.date_input("Data", datetime.today(), key='tf_date')
            if st.form_submit_button("🔄 Trasferisci", use_container_width=True, type="primary"):
                if tf_from == tf_to:
                    st.warning("Scegli due conti diversi.")
                elif tf_amount <= 0:
                    st.warning("L'importo deve essere > 0.")
                else:
                    if dm.add_transfer(tf_from, tf_to, tf_amount, pd.to_datetime(tf_date).date()):
                        st.toast(f"Trasferiti €{tf_amount:,.2f}: {tf_from} → {tf_to}", icon="🔄")
                        st.rerun()
    else:
        st.caption("Servono almeno 2 conti per un trasferimento.")

st.sidebar.divider()

# Backup & Restore
with st.sidebar.expander("💾 Backup & Ripristino", expanded=False):
    _bks = dm.list_backups()
    if _bks:
        _last = os.path.basename(_bks[0]).replace('finance_backup_', '').replace('.zip', '')
        st.caption(f"🗂️ Backup automatici: {len(_bks)} · ultimo {_last}")
    zip_data = dm.export_backup_zip()
    st.download_button(
        label="⬇️ Esporta Backup",
        data=zip_data,
        file_name=f"finance_backup_{datetime.today().strftime('%Y%m%d')}.zip",
        mime="application/zip",
        use_container_width=True,
        key="sidebar_export_btn"
    )
    st.caption("Ripristina da un backup:")
    uploaded_zip = st.file_uploader("Carica ZIP", type="zip", key="sidebar_zip_import", label_visibility="collapsed")
    if uploaded_zip:
        if st.button("📥 Importa", key="sidebar_import_btn", use_container_width=True):
            import tempfile
            with tempfile.NamedTemporaryFile(delete=False, suffix='.zip') as tmp:
                tmp.write(uploaded_zip.getbuffer())
                tmp_path = tmp.name
            success, msg = dm.ingest_zip(tmp_path)
            try:
                os.remove(tmp_path)
            except Exception:
                pass
            if success:
                st.success(msg)
                st.rerun()
            else:
                st.error(msg)

if page == "Home":
    render_dashboard(dm)
elif page == "Inserisci":
    render_quick_entry(dm)
elif page == "Movimenti":
    render_transactions(dm)
elif page == "Ricorrenti":
    render_recurring(dm)
elif page == "Spese condivise":
    render_split(dm)
elif page == "Analisi":
    render_analysis(dm)
elif page == "Investimenti":
    render_investments(dm)
elif page == "Buste Paga":
    render_payslips(dm)
elif page == "Chiusura conti":
    render_account_closing(dm)
elif page == "Tag":
    render_tag_manager(dm)
elif page == "Importa":
    render_importer(dm)
elif page == "Impostazioni":
    render_settings(dm)
