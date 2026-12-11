"""Vista Previsioni: i prossimi mesi con lo stesso modello della Home, spese in
programma, quanto spendi per categoria e affidabilità delle stime."""
import datetime
import streamlit as st
import plotly.graph_objects as go
import pandas as pd
from src.utils import liquid_balance
from src.metrics import (
    in_progress_period,
    last_complete_period,
    monthly_totals,
    MONTH_ABBR,
    spending_forecast,
    typical_income,
    typical_variable,
    category_overview,
    thirteenth_estimate,
    real_income,
    real_expenses,
)
from src.insights import forecast_months, month_commitments, month_outlook, backtest_months, year_recovery

HORIZON = 6


def _lbl(p, in_corso=False):
    return f"{MONTH_ABBR[p.month].capitalize()} {p.year}" + (" (resto)" if in_corso else "")


def render_forecasting(df, full_df=None, data_manager=None):
    st.subheader("Previsioni")
    full = (full_df if full_df is not None else df).copy()
    full['date'] = pd.to_datetime(full['date'])
    df = df.copy()
    df['date'] = pd.to_datetime(df['date'])
    today = pd.Timestamp(datetime.date.today())

    _recovery(full, today, data_manager)
    if data_manager is not None:
        _next_months(full, data_manager, today)
        _past_months(full, data_manager, today)
        _planned(data_manager)

    # --- Per categoria ---
    ref = full
    ip = in_progress_period(full)
    # --- Per categoria: quanto spendi di solito e com'è andato questo mese ---
    st.divider()
    st.markdown("#### Quanto spendi per categoria")
    ref = full_df if full_df is not None else df
    co = category_overview(df, ref_df=ref)
    if co.empty:
        st.info("Dati insufficienti per le categorie.")
    else:
        last_p = last_complete_period(ref)
        cur_lbl = f"{MONTH_ABBR[ip.month]} finora" if ip is not None else None
        st.caption(f"**Media/mese** = ultimi {int(co['n_mesi'].iloc[0])} mesi completi, mesi senza spese inclusi: "
                   "è la cifra da mettere a budget. **Frequenza** dice se la categoria è fissa (12/12) "
                   "o saltuaria (es. viaggi): per quelle saltuarie la media è un accantonamento, non una spesa "
                   "che arriva ogni mese.")

        def stato(r):
            if ip is not None and r['mese_in_corso'] > r['media'] * 1.1 and r['media'] > 0:
                return "questo mese già sopra la media"
            if r['scarto_ultimo'] > max(r['media'] * 0.25, 50):
                return f"{MONTH_ABBR[last_p.month]} sopra la media"
            if r['scarto_ultimo'] < -max(r['media'] * 0.25, 50):
                return f"{MONTH_ABBR[last_p.month]} sotto la media"
            return "nella norma"

        tbl = pd.DataFrame({
            'Categoria': co['categoria'],
            'Media/mese': co['media'].map(lambda v: f"€{v:,.0f}"),
            'Frequenza': co.apply(lambda r: f"{r['mesi_con_spesa']}/{r['n_mesi']} mesi", axis=1),
            f"{MONTH_ABBR[last_p.month].capitalize()} {last_p.year}": co['ultimo'].map(lambda v: f"€{v:,.0f}"),
        })
        if cur_lbl:
            tbl[cur_lbl.capitalize()] = co['mese_in_corso'].map(lambda v: f"€{v:,.0f}")
        tbl['Stato'] = co.apply(stato, axis=1)
        st.dataframe(tbl, use_container_width=True, hide_index=True)
        st.caption(f"Totale medie: €{co['media'].sum():,.0f}/mese (= spesa media mensile).")

    from src.ui.seasonality import render_seasonality
    render_seasonality(df)

    _reliability(df, full)


def _next_months(full, dm, today):
    med, low, high = typical_variable(full, today)
    income = typical_income(full)
    t13 = thirteenth_estimate(dm)
    sal = real_income(full[full['date'] <= today])
    sal = sal[sal['category'] == 'Stipendio']
    typ_salary = float(sal.groupby(sal['date'].dt.to_period('M'))['amount'].sum().tail(6).median()) \
        if not sal.empty else 0.0
    commits = month_commitments(dm, full)
    cur = month_outlook(full, commits, med, typ_salary, thirteenth=t13)
    liq = liquid_balance(full[full['date'] <= today])
    fc = forecast_months(full, dm, HORIZON, today, (med, low, high), income, t13, liq, cur)
    if fc.empty:
        return
    tot = fc['risparmio'].sum()
    last = fc.iloc[-1]
    st.markdown(f"#### Prossimi {HORIZON} mesi")
    st.caption("Come si calcola, per ogni mese: **entrate** = entrata tipica (mediana degli ultimi 12 mesi)"
               + (f", più la tredicesima (€{t13:,.0f}) a dicembre" if t13 else "")
               + "; **spese fisse** = ricorrenti e rate esatte, più le spese in programma; **spese variabili** = "
               f"quanto spendi in un mese normale oltre alle fisse (mediana 12 mesi: €{med:,.0f}, di solito tra "
               f"€{low:,.0f} e €{high:,.0f}). Il mese in corso conta solo quello che manca, come in Home.")
    c1, c2, c3 = st.columns(3)
    c1.metric("Liquidità oggi", f"€{liq:,.0f}")
    c2.metric(f"Risparmio previsto in {HORIZON} mesi", f"€{tot:,.0f}",
              help=f"Tra €{fc['risparmio_min'].sum():,.0f} (mesi di spesa alta) e €{fc['risparmio_max'].sum():,.0f} "
                   "(mesi di spesa bassa)")
    c3.metric(f"Liquidità a fine {_lbl(last['mese'])}", f"€{last['liquidita']:,.0f}",
              help=f"Tra €{last['liquidita_min']:,.0f} e €{last['liquidita_max']:,.0f}")
    st.caption(f"Questo mese, contando tutto il mese come in Home: risparmio previsto **€{cur['risparmio_previsto']:,.0f}**.")

    x = [_lbl(r['mese'], r['in_corso']) for _, r in fc.iterrows()]
    fig = go.Figure()
    fig.add_trace(go.Bar(x=x, y=fc['risparmio'], name='Risparmio del mese',
                         marker_color=['#2E7D32' if v >= 0 else '#C62828' for v in fc['risparmio']],
                         error_y=dict(type='data', symmetric=False, array=fc['risparmio_max'] - fc['risparmio'],
                                      arrayminus=fc['risparmio'] - fc['risparmio_min'], color='#9E9E9E')))
    fig.add_trace(go.Scatter(x=x, y=fc['liquidita'], name='Liquidità a fine mese', mode='lines+markers',
                             line=dict(color='#1565C0', width=2), yaxis='y2'))
    fig.update_layout(height=380, hovermode='x unified', yaxis=dict(title='Risparmio €'),
                      yaxis2=dict(title='Liquidità €', overlaying='y', side='right', showgrid=False),
                      legend=dict(orientation='h', yanchor='bottom', y=1.02))
    st.plotly_chart(fig, width='stretch', key='fc_next_months')

    tbl = pd.DataFrame({
        'Mese': x,
        'Entrate attese': fc['entrate'].map(lambda v: f"€{v:,.0f}"),
        'Spese fisse': fc['fisse'].map(lambda v: f"€{v:,.0f}"),
        'Spese variabili': fc['variabili'].map(lambda v: f"€{v:,.0f}"),
        'Risparmio': fc.apply(lambda r: f"€{r['risparmio']:,.0f}  (€{r['risparmio_min']:,.0f} … €{r['risparmio_max']:,.0f})",
                              axis=1),
        'Liquidità fine mese': fc['liquidita'].map(lambda v: f"€{v:,.0f}"),
    })
    st.dataframe(tbl, hide_index=True, width='stretch')
    with st.expander("Spese fisse mese per mese"):
        if not commits.empty:
            st.markdown(f"**{x[0]}**: " + ", ".join(f"{r['voce']} €{r['importo']:,.0f} ({r['data']:%d/%m})"
                                                    for _, r in commits.iterrows()))
        for (_, r), lab in zip(fc.iloc[1:].iterrows(), x[1:]):
            if r['voci']:
                st.markdown(f"**{lab}**: " + ", ".join(f"{n} €{a:,.0f}" for n, a in r['voci']))
    st.caption("Spese grosse che sai già (viaggi, regali, assicurazione, bollo…)? Mettile qui sotto in "
               "**Spese in programma**: entrano nel mese giusto.")


def _recovery(full, today, dm=None):
    from src.tag_types import event_tags
    rules = dm.rules_engine.rules if dm is not None and hasattr(dm, 'rules_engine') else {}
    ev_tags = event_tags(rules)
    r = year_recovery(full, today=today, event_tags=ev_tags)
    if r is None or r['low_month'] is None:
        return
    lowm = MONTH_ABBR[r['low_month']]
    st.markdown(f"#### Anno {r['year']}: stai recuperando?")
    st.caption("Risparmio cumulato da inizio anno (entrate − spese reali, trasferimenti esclusi). Il punto più basso "
               "è il 'buco' massimo; da lì si misura quanto hai recuperato. Il mese in corso è parziale.")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Punto più basso", f"€{r['low']:,.0f}", help=f"a fine {lowm}")
    c2.metric("Oggi", f"€{r['now']:,.0f}")
    c3.metric("Recuperato", f"{r['recovered_pct']:.0f}%", help=f"€{r['recovered']:,.0f} dal punto più basso")
    if r['pace'] is not None:
        c4.metric(f"Ritmo da {lowm}", f"€{r['pace']:+,.0f}/mese", help="Risparmio medio dei mesi dopo il punto più basso")
    if r['now'] >= 0:
        st.success(f"Il buco di €{-r['low']:,.0f} di fine {lowm} è recuperato: da inizio anno sei a €{r['now']:+,.0f}.")
    elif r['pace'] and r['pace'] > 0:
        st.info(f"Mancano €{-r['now']:,.0f}: a questo ritmo ~{-r['now'] / r['pace']:.0f} mesi.")
    else:
        st.warning(f"Da {lowm} non stai recuperando: sei a €{r['now']:,.0f}.")
    x = [MONTH_ABBR[m].capitalize() for m in r['cum'].index]
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=x, y=r['cum'], name='Risparmio cumulato', mode='lines+markers',
                             line=dict(color='#1565C0', width=3)))
    if r['events_total']:
        fig.add_trace(go.Scatter(x=x, y=r['cum_no_events'], name='Senza gli eventi',
                                 mode='lines', line=dict(color='#9E9E9E', dash='dot')))
    fig.add_hline(y=0, line_color='#BDBDBD')
    fig.update_layout(height=320, hovermode='x unified', yaxis=dict(title='€'),
                      legend=dict(orientation='h', yanchor='bottom', y=1.02))
    st.plotly_chart(fig, width='stretch', key='fc_recovery')
    if r['events_total']:
        ev = r['events']
        st.caption(f"Spese 'evento' dell'anno: **€{r['events_total']:,.0f}** — " + ", ".join(
            f"#{e['evento']} €{e['importo']:,.0f}" for _, e in ev.iterrows()) + ". La linea grigia mostra dove saresti senza.")
    if dm is not None:
        _event_tags_editor(full, dm, rules, ev_tags)


def _event_tags_editor(full, dm, rules, ev_tags):
    with st.expander("Quali spese sono 'eventi'?"):
        st.caption("Un evento è una spesa straordinaria che non fa parte del mese normale: un viaggio, un "
                   "matrimonio, un trasloco. Si segna con un **tag** (es. `#viaggiony`, `#matrimonio`): scegli qui "
                   "quali tag contano come eventi (è il tipo 'evento' in Tag → Tipi). Ogni spesa conta una volta sola anche se ha più tag evento. "
                   "Per un evento nuovo: crea un tag apposta quando inserisci le spese e aggiungilo qui.")
        d = pd.to_datetime(full['date'])
        e = real_expenses(full[d.dt.year >= d.max().year - 1]).explode('tags')
        tot = e.groupby('tags')['amount'].sum().abs().sort_values(ascending=False)
        opts = sorted(set(tot.index.astype(str)) - {'Recurring', 'nan', ''} | set(ev_tags),
                      key=lambda t: -tot.get(t, 0))
        sel = st.multiselect("Tag evento", opts, default=[t for t in ev_tags if t in opts], key='event_tags_sel',
                             format_func=lambda t: f"#{t} (€{tot.get(t, 0):,.0f} negli ultimi 2 anni)")
        if st.button("Salva", key='event_tags_save') and set(sel) != set(ev_tags):
            tt = dict(rules.get('tag_types') or {})
            for t in set(ev_tags) - set(sel):
                tt[t] = 'cosa'
            for t in sel:
                tt[t] = 'evento'
            rules['tag_types'] = tt
            rules.pop('event_tags', None)
            dm.rules_engine.save_rules(rules)
            st.rerun()


def _past_months(full, dm, today):
    bt = backtest_months(full, HORIZON, today, thirteenth_estimate(dm))
    if bt.empty:
        return
    st.markdown(f"#### Com'è andata: previsto vs reale (ultimi {len(bt)} mesi)")
    st.caption("Per ogni mese, la previsione fatta con lo stesso metodo usando **solo i dati fino al mese prima**, "
               "confrontata con quello che è successo. Le spese fisse sono note in anticipo: lo scarto viene da "
               "entrate diverse dal solito o da spese variabili sopra/sotto un mese normale.")
    x = [_lbl(p) for p in bt['mese']]
    inside = ((bt['risparmio'] >= bt['risparmio_min']) & (bt['risparmio'] <= bt['risparmio_max'])).sum()
    c1, c2, c3 = st.columns(3)
    c1.metric("Risparmio previsto", f"€{bt['risparmio_prev'].sum():,.0f}")
    c2.metric("Risparmio reale", f"€{bt['risparmio'].sum():,.0f}",
              delta=f"€{bt['scarto'].sum():+,.0f} vs previsto")
    c3.metric("Mesi dentro l'intervallo", f"{inside} su {len(bt)}",
              help="Mesi in cui il risparmio reale è caduto nell'intervallo previsto (spesa variabile tra 10° e 90° percentile)")
    fig = go.Figure()
    fig.add_trace(go.Bar(x=x, y=bt['risparmio_prev'], name='Previsto', marker_color='#90A4AE',
                         error_y=dict(type='data', symmetric=False, array=bt['risparmio_max'] - bt['risparmio_prev'],
                                      arrayminus=bt['risparmio_prev'] - bt['risparmio_min'], color='#607D8B')))
    fig.add_trace(go.Bar(x=x, y=bt['risparmio'], name='Reale',
                         marker_color=['#2E7D32' if v >= 0 else '#C62828' for v in bt['risparmio']]))
    fig.update_layout(barmode='group', height=340, hovermode='x unified', yaxis=dict(title='Risparmio €'),
                      legend=dict(orientation='h', yanchor='bottom', y=1.02))
    st.plotly_chart(fig, width='stretch', key='fc_past_months')

    def why(r):
        di = r['entrate'] - r['entrate_prev']
        dv = r['variabili_prev'] - r['variabili']
        parts = []
        if abs(di) >= 100:
            parts.append(f"entrate {'+' if di > 0 else '−'}€{abs(di):,.0f}")
        if abs(dv) >= 100:
            parts.append(f"variabili {'−' if dv > 0 else '+'}€{abs(dv):,.0f}")
        return ", ".join(parts) or "come previsto"
    tbl = pd.DataFrame({
        'Mese': x,
        'Entrate prev./reali': bt.apply(lambda r: f"€{r['entrate_prev']:,.0f} / €{r['entrate']:,.0f}", axis=1),
        'Spese fisse': bt['fisse'].map(lambda v: f"€{v:,.0f}"),
        'Variabili prev./reali': bt.apply(lambda r: f"€{r['variabili_prev']:,.0f} / €{r['variabili']:,.0f}", axis=1),
        'Risparmio prev.': bt['risparmio_prev'].map(lambda v: f"€{v:,.0f}"),
        'Risparmio reale': bt['risparmio'].map(lambda v: f"€{v:,.0f}"),
        'Scarto': bt['scarto'].map(lambda v: f"€{v:+,.0f}"),
        'Perché': bt.apply(why, axis=1),
    })
    st.dataframe(tbl, hide_index=True, width='stretch')


def _planned(dm):
    st.markdown("#### Spese in programma")
    today = datetime.date.today()
    with st.form("planned_add_form", clear_on_submit=True):
        pc1, pc2, pc3 = st.columns([3, 2, 2])
        name = pc1.text_input("Descrizione", placeholder="es. Assicurazione auto")
        amount = pc2.number_input("Importo €", min_value=0.0, step=10.0)
        due = pc3.date_input("Entro il", value=today + datetime.timedelta(days=30), min_value=today,
                             format="DD/MM/YYYY")
        if st.form_submit_button("Aggiungi in programma"):
            if name and amount > 0:
                dm.add_planned(name, amount, due)
                st.rerun()
    pl = dm.get_planned()
    if pl is None or pl.empty:
        st.caption("Nessuna spesa in programma.")
        return
    pl = pl.copy()
    pl['due_date'] = pd.to_datetime(pl['due_date'])
    for _, p in pl.sort_values('due_date').iterrows():
        a, b, c, d = st.columns([4, 2, 2, 1])
        a.markdown(f"**{p['name']}**" + (" · passata" if p['due_date'].date() < today else ""))
        b.markdown(f"€{abs(p['amount']):,.0f}")
        c.caption(p['due_date'].strftime('%d/%m/%Y'))
        if d.button("Elimina", key=f"del_pl_{p['id']}"):
            dm.delete_planned(p['id'])
            st.rerun()


def _reliability(df, full):
    series = monthly_totals(df, 'expense', ref_df=full)
    fc = spending_forecast(series)
    if fc is None:
        return
    with st.expander("Quanto sono affidabili queste stime?"):
        st.caption("Le spese di un mese oscillano molto (viaggi, regali, casa): per questo le previsioni "
                   "mostrano sempre un intervallo. Qui sotto, quanto avrebbe sbagliato in passato una stima "
                   "fatta con i soli mesi precedenti.")
        c1, c2 = st.columns(2)
        if fc['mae'] is not None:
            c1.metric("Errore medio su un mese", f"±€{fc['mae']:,.0f}", help=f"±{fc['mae_pct']:.0f}%")
        if fc['trend_pct'] is not None:
            c2.metric("Spesa totale: ultimi 12 mesi vs 12 precedenti", f"{fc['trend_pct']:+.0f}%")
        hist = series.tail(24)
        fig = go.Figure(go.Bar(x=[p.to_timestamp() for p in hist.index], y=hist.values, marker_color='#90A4AE',
                               name='Spesa totale del mese'))
        fig.add_trace(go.Scatter(x=[p.to_timestamp() for p in hist.index],
                                 y=series.rolling(12, min_periods=6).mean().tail(24).values,
                                 name='Media 12 mesi', line=dict(color='#C62828')))
        fig.update_layout(height=320, hovermode='x unified', legend=dict(orientation='h', y=1.1))
        st.plotly_chart(fig, width='stretch', key='fc_reliability')
