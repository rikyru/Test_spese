"""Vista Analisi Tag."""
import streamlit as st
import plotly.graph_objects as go
import pandas as pd
from src.metrics import (
    real_expenses,
    in_progress_period,
)


# ---------------------------------------------------------------------------
# TAG ANALYSIS
# ---------------------------------------------------------------------------

def render_tag_analysis(df, data_manager=None):
    st.subheader("Analisi Tag")
    _by_type(df, data_manager)
    st.divider()
    st.markdown("#### Un tag nel dettaglio")

    df_tags = df.copy().explode('tags')
    df_tags['tags'] = df_tags['tags'].astype(str)
    df_tags = df_tags[~df_tags['tags'].isin(['nan', '', 'None'])]

    if df_tags.empty:
        st.info("Nessun tag trovato nei dati.")
        return

    all_tags = sorted(df_tags['tags'].unique())
    selected_tag = st.selectbox("Tag da analizzare", all_tags)

    if not selected_tag:
        return

    tag_data = df_tags[df_tags['tags'] == selected_tag].copy()
    tag_data['date'] = pd.to_datetime(tag_data['date'])

    expenses_only = real_expenses(tag_data)
    expenses_only['abs_amount'] = expenses_only['amount'].abs()

    total_tag = expenses_only['abs_amount'].sum() if not expenses_only.empty else 0
    avg_tag = expenses_only['abs_amount'].mean() if not expenses_only.empty else 0
    count_tag = len(expenses_only)

    cols = st.columns(3)
    cols[0].metric(f"Totale Speso ({selected_tag})", f"€{total_tag:,.2f}")
    cols[1].metric("Media per Transazione", f"€{avg_tag:,.2f}")
    cols[2].metric("Numero Transazioni", str(count_tag))

    if expenses_only.empty:
        st.info("Nessuna spesa con questo tag.")
        return

    # Monthly trend
    expenses_only['month_year'] = expenses_only['date'].dt.to_period('M')
    monthly_tag = expenses_only.groupby('month_year')['abs_amount'].sum().reset_index()
    _ip = in_progress_period(df)
    if _ip is not None and (monthly_tag['month_year'] == _ip).any():
        _now = float(monthly_tag.loc[monthly_tag['month_year'] == _ip, 'abs_amount'].sum())
        monthly_tag = monthly_tag[monthly_tag['month_year'] != _ip]   # trend su mesi completi
        st.caption(f"Mese in corso ({_ip}) escluso dal trend — finora €{_now:,.0f}.")
    monthly_tag['month_str'] = monthly_tag['month_year'].astype(str)

    fig_trend = go.Figure()
    fig_trend.add_trace(go.Bar(
        x=monthly_tag['month_str'], y=monthly_tag['abs_amount'],
        name='Spesa mensile', marker_color='#636EFA', opacity=0.7
    ))
    if len(monthly_tag) >= 3:
        # Moving average
        monthly_tag['ma3'] = monthly_tag['abs_amount'].rolling(3, min_periods=1).mean()
        fig_trend.add_trace(go.Scatter(
            x=monthly_tag['month_str'], y=monthly_tag['ma3'],
            name='Media mobile 3m', mode='lines+markers',
            line=dict(color='#EF553B', width=2, dash='dot')
        ))
    fig_trend.update_layout(title=f"Trend Mensile — #{selected_tag}", xaxis_title="Mese",
                             yaxis_title="€", hovermode="x unified", height=350)
    st.plotly_chart(fig_trend, use_container_width=True)

    # Top transactions for this tag
    st.markdown("**Transazioni più recenti con questo tag**")
    display = expenses_only.sort_values('date', ascending=False)[['date', 'description', 'category', 'abs_amount']].head(15).copy()
    display['abs_amount'] = display['abs_amount'].apply(lambda x: f"€{x:,.2f}")
    display.columns = ['Data', 'Descrizione', 'Categoria', 'Importo']
    st.dataframe(display, use_container_width=True, hide_index=True)


KIND_LABEL = {'negozio': 'Negozi', 'cosa': 'Cose', 'per chi': 'Per chi', 'occasione': 'Occasioni',
              'evento': 'Eventi', 'servizio': 'Servizi e abbonamenti'}


def _by_type(df, dm):
    from src.tag_types import tag_types
    from src.insights import tags_by_type
    rules = dm.rules_engine.rules if dm is not None and hasattr(dm, 'rules_engine') else {}
    types = tag_types(rules)
    kind = st.segmented_control("Guarda i tag per tipo", list(KIND_LABEL), default='negozio',
                                format_func=KIND_LABEL.get, key='tag_kind') or 'negozio'
    s, years = tags_by_type(df, types, kind)
    if s.empty:
        st.caption("Nessuna spesa con tag di questo tipo nel periodo. I tipi si assegnano in Tag → Tipi di tag.")
        return
    if kind == 'negozio':
        st.caption("Dove compri, ultimi 12 mesi: quanto lasci in ogni negozio, quante volte ci vai e lo scontrino medio. "
                   "Confronta negozi della stessa categoria (es. supermercati) per capire dove spendi di più a visita.")
    elif kind in ('per chi', 'occasione'):
        st.caption("Una spesa può avere sia 'per chi' sia 'occasione' (es. regalo a Cri per Natale): conta in entrambe.")
    else:
        st.caption("Ultimi 12 mesi e totale del periodo selezionato. Una spesa con più tag dello stesso tipo conta in ciascuno.")
    cats = sorted(s['categoria'].unique())
    if kind == 'negozio' and len(cats) > 1:
        sel = st.selectbox("Categoria", ['Tutte'] + cats, index=(cats.index('Spesa alimentare') + 1)
                           if 'Spesa alimentare' in cats else 0, key='tag_kind_cat')
        if sel != 'Tutte':
            s = s[s['categoria'] == sel].copy()
            tot12 = s['ultimi_12_mesi'].sum()
            s['quota'] = s['ultimi_12_mesi'] / tot12 * 100 if tot12 else 0.0
    top = s[s['ultimi_12_mesi'] > 0].head(15)
    if not top.empty:
        fig = go.Figure(go.Bar(x=top['ultimi_12_mesi'], y='#' + top['tag'], orientation='h', marker_color='#1565C0',
                               text=top['quota'].map(lambda v: f"{v:.0f}%"), textposition='outside'))
        fig.update_layout(height=max(220, 28 * len(top) + 60), yaxis=dict(autorange='reversed'),
                          xaxis_title='€ ultimi 12 mesi', margin=dict(l=10, r=40, t=10, b=30))
        st.plotly_chart(fig, width='stretch', key=f'tag_kind_chart_{kind}')
    tbl = pd.DataFrame({
        'Tag': '#' + s['tag'],
        'Ultimi 12 mesi': s['ultimi_12_mesi'].map(lambda v: f"€{v:,.0f}"),
        'Quota': s['quota'].map(lambda v: f"{v:.0f}%"),
        'Volte/mese' if kind == 'negozio' else 'Volte (12 mesi)':
            s['volte_mese'].map(lambda v: f"{v:.1f}") if kind == 'negozio' else (s['volte_mese'] * 12).round().astype(int),
        'Scontrino medio' if kind == 'negozio' else 'Media per volta': s['media'].map(lambda v: f"€{v:,.2f}"),
        'Totale periodo': s['totale'].map(lambda v: f"€{v:,.0f}"),
        'Categoria': s['categoria'],
        'Ultima volta': s['ultimo'].dt.strftime('%d/%m/%Y'),
    })
    st.dataframe(tbl, hide_index=True, width='stretch')
    if years.shape[1] > 1:
        with st.expander("Anno per anno"):
            y = years.loc[[t for t in s['tag'] if t in years.index]]
            y.index = '#' + y.index
            st.dataframe(y.map(lambda v: f"€{v:,.0f}" if v else "–"), width='stretch')
