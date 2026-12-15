import streamlit as st
import os
import pandas as pd
import json
from src.data_manager import DataManager
from src.pdf_parser import PDFParser
from src import ev_split
from src.ocr_engine import OCREngine
from src.ui.styling import get_chart_colors

def render_importer(data_manager: DataManager):
    st.header("📥 Importa dati")
    
    # Check for Pending Imports — derive data dir from DB_PATH (same as DataManager)
    db_path = os.environ.get('DB_PATH', 'finance_data/finance.duckdb')
    data_dir = os.path.dirname(db_path) or 'finance_data'
    os.makedirs(data_dir, exist_ok=True)
    pending_file = os.path.join(data_dir, "pending_transactions.json")
    pending_data = []
    if os.path.exists(pending_file):
        try:
            with open(pending_file, 'r') as f:
                pending_data = json.load(f)
        except:
            pass

    # Tabs
    tab_names = ["📂 Bulk Import (ZIP)", "📄 Scan Bill (PDF)", "📷 Screenshot Import"]
    if pending_data:
        tab_names.insert(0, "🧐 Review Pending Utils")
        
    tabs = st.tabs(tab_names)
    
    # Adjust index
    tab_offset = 1 if pending_data else 0
    
    if pending_data:
        with tabs[0]:
            st.subheader(f"⚠️ Da controllare ({len(pending_data)} movimenti)")
            st.info("Movimenti rilevati da screenshot/chat: controllali e confermali.")
            
            # Wizard style: Show one at a time or list? 
            # List is better for overview, but wizard ensures quality.
            # Let's do an Expander for each, open the first one by default?
            # Or a "Process Next" flow.
            
            # Let's show a table of all, and an editor for the "Current" one (first in list)
            
            if not pending_data:
                st.success("Tutto controllato!")
            else:
                # Current item to review (always index 0)
                current_tx = pending_data[0]
                
                with st.container(border=True):
                    st.markdown(f"### Reviewing: **{current_tx.get('description')}**")
                    
                    col1, col2 = st.columns(2)
                    with col1:
                        p_date = st.date_input("Data", pd.to_datetime(current_tx.get('date')).date())
                        p_amount = st.number_input("Importo", value=float(current_tx.get('amount')), step=0.01)
                        p_type = "Expense" if p_amount < 0 else "Income"
                        
                    with col2:
                        # Category
                        cats = data_manager.get_unique_categories() + ["New..."]
                        # Try to guess category from history or rules
                        suggested_cat = "General"
                        if hasattr(data_manager, 'rules_engine'):
                             # Quick check history
                             pass 
                        
                        p_cat = st.selectbox("Categoria", cats, index=0)
                        if p_cat == "New...":
                            p_cat = st.text_input("Nome nuova categoria")
                            
                        # Wallet
                        accounts = data_manager.get_unique_accounts(include_archived=False)
                        p_account = st.selectbox("Conto", accounts if accounts else ["Cash"])
                        
                    # Tags
                    p_tags_str = st.text_input("Tag (separati da virgola)", value="")
                    
                    p_nec = st.radio("Necessità", ["Need", "Want"], horizontal=True)
                    
                    col_b1, col_b2 = st.columns([1, 1])
                    if col_b1.button("✅ Confirm & Add", type="primary", use_container_width=True):
                         # Add to DB
                         final_tags = [t.strip() for t in p_tags_str.split(',') if t.strip()]
                         
                         new_row = pd.DataFrame([{
                            'date': pd.to_datetime(p_date),
                            'amount': p_amount,
                            'currency': 'EUR',
                            'account': p_account,
                            'category': p_cat,
                            'tags': final_tags,
                            'description': current_tx.get('description'),
                            'type': p_type,
                            'source_file': 'screenshot_review',
                            'original_description': current_tx.get('description'),
                            'necessity': p_nec
                        }])
                         
                         data_manager._process_and_insert(new_row, 'screenshot_review')
                         st.toast("Transaction Added!", icon="✅")
                         
                         # Remove from list
                         pending_data.pop(0)
                         with open(pending_file, 'w') as f:
                             json.dump(pending_data, f, indent=4)
                             
                         st.rerun()
                         
                    if col_b2.button("❌ Discard/Ignore", use_container_width=True):
                         pending_data.pop(0)
                         with open(pending_file, 'w') as f:
                             json.dump(pending_data, f, indent=4)
                         st.rerun()
                         
                st.write("---")
                st.caption(f"Ancora da controllare: {len(pending_data)}")
                if len(pending_data) > 1:
                    with st.expander("Vedi i prossimi in coda"):
                         st.table(pd.DataFrame(pending_data[1:]))

    with tabs[tab_offset]:
        st.subheader("Importa backup / export")
        uploaded_file = st.file_uploader("Carica il file ZIP con i CSV", type="zip")
        
        respect_cat = st.checkbox(
            "Rispetta le categorie del file (usa le regole solo per quelle vuote)",
            value=True,
            help="Se attivo, le categorie già presenti nel file NON vengono sovrascritte "
                 "dalle regole per parola chiave. Disattiva per ri-categorizzare tutto dalle regole."
        )

        if uploaded_file:
            # Save temp file
            temp_path = uploaded_file.name
            with open(temp_path, "wb") as f:
                f.write(uploaded_file.getbuffer())

            if st.button("Importa"):
                with st.spinner("Importing and normalizing..."):
                    success, msg = data_manager.ingest_zip(temp_path, respect_existing_category=respect_cat)
                    if success:
                        st.success(f"Done! {msg}")
                        # Clean up
                        try:
                            os.remove(temp_path)
                        except:
                            pass
                    else:
                        st.error(f"Errore: {msg}")

    with tabs[tab_offset + 1]:
        st.subheader("Importa bolletta")
        pdf_file = st.file_uploader("Carica la bolletta PDF", type="pdf")
        
        if pdf_file:
            if 'bill_data' not in st.session_state or st.session_state.get('last_pdf') != pdf_file.name:
                with st.spinner("Scanning document..."):
                    parser = PDFParser()
                    st.session_state.bill_data = parser.extract_bill_data(pdf_file)
                    st.session_state.last_pdf = pdf_file.name
            
            data = st.session_state.bill_data
            
            if "error" in data:
                st.error(data["error"])
            else:
                st.success(f"Rilevata bolletta: {data.get('bill_type')}")

                # Bolletta luce Octopus: quota ricarica Golf da Home Assistant
                octo = data.get('octopus')
                share = None
                if octo:
                    if st.session_state.get('ev_share_pdf') != pdf_file.name:
                        try:
                            st.session_state.ev_share = ev_split.golf_share(ev_split.fetch_golf_daily(), octo)
                        except ev_split.EVSplitError as e:
                            st.session_state.ev_share = {'errore': str(e)}
                        st.session_state.ev_share_pdf = pdf_file.name
                    share = st.session_state.ev_share
                    if 'errore' in share:
                        st.warning(f"Quota Golf non calcolata: {share['errore']}. Puoi inserirla a mano.")
                        share = {'golf_kwh': 0.0, 'prezzo': round(octo['totale'] / octo['kwh'], 4) if octo['kwh'] else 0.0,
                                 'quota': 0.0, 'mancanti': []}
                    else:
                        st.info(f"{octo['numero']}: {octo['kwh']:.0f} kWh, {octo['totale']:.2f} €. "
                                f"Ricarica Golf: {share['golf_kwh']} kWh × {share['prezzo']:.4f} €/kWh = "
                                f"**{share['quota']:.2f} €** (non divisa).")
                    if share['mancanti']:
                        st.warning(f"Home Assistant non ha ancora i dati di {len(share['mancanti'])} giorni del periodo "
                                   f"(dal {share['mancanti'][0]:%d/%m}): la quota è sottostimata.")

                with st.form("bill_confirm_form"):
                    col1, col2 = st.columns(2)
                    b_date = col1.date_input("Date", data.get('date'))
                    b_amount = col2.number_input("Amount (Expense)", value=abs(data.get('amount', 0.0)), step=0.01)
                    
                    b_desc = st.text_input("Descrizione", data.get('description'))
                    
                    # Category selection
                    cats = data_manager.get_unique_categories() + ["Fatture"]
                    # Ensure Fatture is in list and unique
                    cats = sorted(list(set(cats)))
                    
                    default_cat_idx = 0
                    if "Fatture" in cats:
                        default_cat_idx = cats.index("Fatture")
                    
                    b_cat = st.selectbox("Categoria", cats, index=default_cat_idx)
                    
                    # Wallet selection
                    accounts = data_manager.get_unique_accounts(include_archived=False)
                    b_account = st.selectbox("Pagata dal conto", accounts if accounts else ["Cash"])
                    
                    # Tags
                    b_tags = st.text_input("Tag (separati da virgola)", ", ".join(data.get('tags', [])))

                    ev_on, ev_quota = False, 0.0
                    if octo:
                        ev_on = st.checkbox(f"Separa la ricarica Golf ({ev_split.EV_CATEGORY}, non divisa)", value=True)
                        ev_quota = st.number_input("Quota ricarica Golf (€)", min_value=0.0, value=float(share['quota']),
                                                   step=0.01)

                    submitted = st.form_submit_button("Registra la bolletta")
                    
                    if submitted:
                        # Prepare row
                        final_tags = [t.strip() for t in b_tags.split(',') if t.strip()]
                        
                        base = {'date': pd.to_datetime(b_date), 'currency': 'EUR', 'account': b_account,
                                'type': 'Expense', 'source_file': 'pdf_import', 'necessity': 'Need'}
                        rows = [{**base, 'amount': -abs(b_amount), 'category': b_cat, 'tags': final_tags,
                                 'description': b_desc, 'original_description': b_desc}]
                        if ev_on and ev_quota > 0:
                            luce_amt, ev_amt = ev_split.split_amounts(abs(b_amount), ev_quota)
                            golf_kwh = share['golf_kwh'] if abs(ev_amt - share['quota']) < 0.005 else \
                                round(ev_amt / share['prezzo'], 1) if share['prezzo'] else 0.0
                            note = ev_split.note_text(octo, golf_kwh, share['prezzo'], ev_amt)
                            rows[0].update(amount=-luce_amt, notes=note)
                            rows.append({**base, 'amount': -ev_amt, 'category': ev_split.EV_CATEGORY,
                                         'tags': list(ev_split.EV_TAGS), 'description': ev_split.EV_DESCRIPTION,
                                         'original_description': ev_split.EV_DESCRIPTION, 'notes': note})
                        new_row = pd.DataFrame(rows)
                        
                        try:
                            data_manager._process_and_insert(new_row, 'pdf_import')
                            st.toast("Bill Imported Successfully!", icon="📄")
                            # Clear state
                            del st.session_state.bill_data
                            st.session_state.pop('ev_share_pdf', None)
                            st.rerun()
                        except Exception as e:
                            st.error(f"Errore nel salvataggio: {e}")

    with tabs[tab_offset + 2]:
        st.subheader("Importa da screenshot")
        st.info("Carica uno screenshot dell'app della banca o della lista movimenti: l'app prova a leggerne il testo (OCR).")
        
        uploaded_img = st.file_uploader("Carica screenshot", type=["png", "jpg", "jpeg"])
        
        if uploaded_img:
            st.image(uploaded_img, caption="Preview", width=300)
            
            if st.button("🔍 Leggi screenshot"):
                status = st.status("Processing screenshot...", expanded=True)
                try:
                    status.write("⏳ Loading OCR engine (first run downloads models ~100MB)...")
                    ocr = OCREngine()
                    status.write("✅ OCR Engine ready!")
                    
                    status.write("🔍 Reading text from image...")
                    img_bytes = uploaded_img.read()
                    results, raw_text = ocr.extract_transaction_data(img_bytes)
                    
                    if results:
                        status.update(label="✅ Done!", state="complete")
                        st.success(f"Trovati {len(results)} movimenti!")
                        
                        # Append to pending
                        current_pending = []
                        if os.path.exists(pending_file):
                            try:
                                with open(pending_file, 'r') as f:
                                    current_pending = json.load(f)
                            except:
                                pass
                        
                        current_pending.extend(results)
                        
                        with open(pending_file, 'w') as f:
                            json.dump(current_pending, f, indent=4)
                            
                        st.toast("Transactions added to Review Queue!", icon="🚀")
                        st.rerun()
                    else:
                        status.update(label="⚠️ No transactions found", state="complete")
                        st.warning("Nessun movimento trovato. Prova a ritagliare l'immagine sulla sola lista.")
                        with st.expander("Show Debug (Raw Text)"):
                            st.write(raw_text)
                            st.caption("Se qui vedi il testo ma i movimenti non sono stati letti, copialo e segnalalo.")
                        
                except Exception as e:
                    import traceback
                    status.update(label="❌ Error", state="error")
                    st.error(f"Errore OCR: {e}")
                    with st.expander("Dettagli errore"):
                        st.code(traceback.format_exc())
