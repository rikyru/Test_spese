"""Test di rate, stagionalità, qualità dati e resoconto mese."""
import datetime
import pandas as pd
import pytest
from tests.test_data_manager import dm  # noqa: F401
from src.insights import (installments_overview, seasonal_index, unmatched_transfers,
                          negative_accounts, stale_accounts, possible_duplicates)


def test_installments_overview_plan_and_end():
    rec = pd.DataFrame([
        {'name': 'Tablet', 'amount': -60.0, 'frequency': 'Monthly', 'next_date': datetime.date(2026, 12, 6),
         'remaining_installments': 3, 'installments_total': 4},
        {'name': 'Bici', 'amount': -40.0, 'frequency': 'Monthly', 'next_date': datetime.date(2026, 11, 28),
         'remaining_installments': 1, 'installments_total': 1},
        {'name': 'Mutuo', 'amount': -390.0, 'frequency': 'Monthly', 'next_date': datetime.date(2026, 11, 28),
         'remaining_installments': None, 'installments_total': None},
    ])
    rows, plan = installments_overview(rec)
    assert list(rows['nome']) == ['Bici', 'Tablet']
    assert rows.set_index('nome').loc['Tablet', 'ultima'] == datetime.date(2027, 2, 6)
    assert plan[pd.Period('2026-11', 'M')] == 40.0 and plan[pd.Period('2027-02', 'M')] == 60.0
    assert rows.set_index('nome').loc['Tablet', 'residuo'] == 180.0
    assert bool(rows.set_index('nome').loc['Bici', 'nuova'])


def test_seasonal_index_detects_peak_and_needs_history():
    idx = pd.period_range('2022-01', periods=36, freq='M')
    s = pd.Series([2000.0 if p.month == 12 else 1000.0 for p in idx], index=idx)
    si = seasonal_index(s, shrink=0.0)
    assert si.loc[12, 'indice'] > 1.5 and si.loc[6, 'indice'] < 1.0
    short = seasonal_index(s.tail(12))
    assert (short['indice'] == 1.0).all()


def _df(rows):
    return pd.DataFrame(rows, columns=['date', 'account', 'type', 'amount', 'description', 'category', 'source_file'])


def test_unmatched_transfers():
    df = _df([
        ('2026-01-01', 'A', 'Outgoing Transfer', -100.0, 'x', None, ''),
        ('2026-01-02', 'B', 'Incoming Transfer', 100.0, 'x', None, ''),
        ('2026-02-01', 'A', 'Outgoing Transfer', -50.0, 'y', None, ''),     # senza controparte
    ])
    u = unmatched_transfers(df)
    assert list(u['amount']) == [-50.0]


def test_negative_and_stale_accounts():
    df = _df([
        ('2025-01-01', 'BNL', 'Income', 100.0, '', 'X', ''),
        ('2026-01-01', 'BNL', 'Expense', -390.0, '', 'Casa', ''),
        ('2020-01-01', 'Vecchio', 'Income', 50.0, '', 'X', ''),
        ('2026-01-01', 'Partner', 'Expense', -80.0, '', 'X', ''),
    ])
    neg = negative_accounts(df, virtual={'Partner'})
    assert list(neg['conto']) == ['BNL'] and neg['saldo'].iloc[0] == -290.0
    st_ = stale_accounts(df, days=45, today='2026-11-01', virtual={'Partner'})
    assert set(st_['conto']) == {'BNL', 'Vecchio'}


def test_possible_duplicates_ignores_recurring():
    df = _df([
        ('2026-01-01', 'A', 'Expense', -10.0, 'bar', 'X', 'csv'),
        ('2026-01-01', 'A', 'Expense', -10.0, 'bar', 'X', 'csv'),
        ('2026-01-05', 'A', 'Expense', -5.0, 'rata', 'X', 'Recurring'),
        ('2026-01-05', 'A', 'Expense', -5.0, 'rata', 'X', 'Recurring'),
    ])
    df['tags'] = [['bar'], ['bar'], [], []]
    assert len(possible_duplicates(df)) == 2
    df.loc[1, 'tags'] = ['pizza']
    assert possible_duplicates(df).empty


def test_month_summary_compares_with_previous_12_months():
    from src.ui.month_report import month_summary
    rows = []
    for m in range(1, 13):
        rows.append((f'2025-{m:02d}-05', 'C', 'Expense', -1000.0, 'spesa', 'Spesa', 'csv'))
        rows.append((f'2025-{m:02d}-27', 'C', 'Income', 2000.0, 'stip', 'Stipendio', 'csv'))
    rows.append(('2026-01-05', 'C', 'Expense', -1500.0, 'spesa', 'Spesa', 'csv'))
    rows.append(('2026-01-27', 'C', 'Income', 2000.0, 'stip', 'Stipendio', 'csv'))
    df = _df(rows)
    df['tags'] = [[] for _ in range(len(df))]
    df['necessity'] = 'Need'
    s = month_summary(df, pd.Period('2026-01', 'M'), {}, {'excluded': [], 'monthly': 600, 'enabled': True})
    assert s['spent'] == 1500.0 and s['avg12'] == 1000.0 and s['same_last_year'] == 1000.0
    cat = s['cats'].set_index('categoria').loc['Spesa']
    assert cat['media'] == 1000.0 and cat['scarto'] == 500.0
    assert s['salary']['saldo'] == 500.0


# --- Investimenti ---
def _ocr_item(x, y, text, w=100, h=18):
    return ([[x, y], [x + w, y], [x + w, y + h], [x, y + h]], text, 0.9)


def test_parse_revolut_screenshot_and_reconcile():
    from src.investments import parse_revolut_screenshot, reconcile_with_total
    items = [_ocr_item(87, 352, 'Conto di intermediazione'), _ocr_item(87, 375, '199,99 €'), _ocr_item(161, 375, '17,39%'),
             _ocr_item(84, 436, 'Saldo disponibile'), _ocr_item(337, 439, '1,12 €'),
             _ocr_item(85, 503, 'STMicroelectronics N.V'), _ocr_item(323, 503, '67,87 €'),
             _ocr_item(85, 525, '1,62 SGM . 41,78 €'), _ocr_item(337, 525, '9,51%'),
             _ocr_item(85, 579, 'Knorr-Bremse AG'), _ocr_item(321, 579, '52,57 €'),
             _ocr_item(85, 601, '0,53 KBX . 99,10 €'), _ocr_item(347, 601, '42%'),
             _ocr_item(84, 654, 'L&G Cyber Security Acc ETF'), _ocr_item(321, 655, '45,37 €'),
             _ocr_item(85, 677, '1,1 USPY'), _ocr_item(157, 679, '40,91 €'), _ocr_item(333, 677, '9,26%'),
             _ocr_item(84, 728, 'Ionq'), _ocr_item(319, 731, '33,06 €'),
             _ocr_item(85, 753, '1,27 IONQ . 28,74 $'), _ocr_item(327, 755, '42,94%')]
    p = parse_revolut_screenshot(items)          # senza immagine: segno non ricavabile → positivo
    assert p['total'] == 199.99 and p['cash'] == 1.12 and len(p['positions']) == 4
    syms = [x['symbol'] for x in p['positions']]
    assert syms == ['SGM', 'KBX', 'USPY', 'IONQ']
    assert p['positions'][3]['currency'] == 'USD' and p['positions'][0]['qty'] == 1.62
    # con i segni (come dal colore rosso) e la % di KBX letta male
    p['total_pct'] = -17.39
    for x in p['positions']:
        x['pct'] = -abs(x['pct'])
    r = reconcile_with_total(p)
    kbx = r['positions'][1]
    assert kbx.get('fixed') and kbx['pct'] == pytest.approx(-9.4, abs=0.05)
    assert r['positions'][3]['pct'] == -42.94


def test_portfolio_value_and_pac():
    from src.investments import portfolio_value, pac_projection, guess_yahoo
    h = pd.DataFrame([{'name': 'A', 'yahoo': 'A.DE', 'qty': 2.0, 'value': 100.0, 'cost': 120.0, 'is_cash': False},
                      {'name': 'B', 'yahoo': 'B', 'qty': 1.0, 'value': 50.0, 'cost': 40.0, 'is_cash': False},
                      {'name': 'Liquidità', 'yahoo': None, 'qty': None, 'value': 5.0, 'cost': 5.0, 'is_cash': True}])
    pv = portfolio_value(h, {'A.DE': (60.0, 'EUR'), 'B': (110.0, 'USD')}, {'USD': 1.1})
    assert list(pv['value_now']) == pytest.approx([120.0, 100.0, 5.0])
    assert pv.loc[0, 'gain'] == pytest.approx(0.0) and pv.loc[1, 'gain_pct'] == pytest.approx(150.0)
    assert guess_yahoo('KBX', 'EUR') == 'KBX.DE' and guess_yahoo('IONQ', 'USD') == 'IONQ'
    s = pac_projection(100, 2, 0.0)
    assert list(s) == [1200.0, 2400.0]
    assert pac_projection(100, 1, 0.05).iloc[-1] > 1200


def test_add_purchase_new_and_existing_position(dm):
    import datetime
    from src.investments import add_purchase, latest_snapshot
    acc = 'Investimenti Revolut'
    d0 = datetime.date(2026, 11, 13)
    dm.save_investment_snapshot(d0, acc, [
        {'name': 'STM', 'yahoo': 'SGM.DE', 'qty': 1.62, 'value': 67.87, 'cost': 75.0, 'currency': 'EUR'},
        {'name': 'Liquidità', 'value': 1.12, 'cost': 1.12, 'is_cash': True, 'currency': 'EUR'}])
    d1 = datetime.date(2026, 11, 16)
    q = add_purchase(dm, acc, 'NVIDIA', 'NVDA', 50.0, d1, from_account='Portafoglio', price_eur=160.0, currency='USD')
    assert q == pytest.approx(0.3125)
    snap = latest_snapshot(dm, acc).set_index('name')
    assert snap.loc['NVIDIA', 'cost'] == 50.0 and snap.loc['STM', 'qty'] == 1.62
    bal = dm.get_account_balances()
    assert bal['Portafoglio'] == -50.0 and bal[acc] == 50.0
    # secondo acquisto stesso titolo, pagato con la liquidità del conto
    add_purchase(dm, acc, 'NVIDIA', 'NVDA', 1.0, d1, from_account=None, qty=0.01)
    snap = latest_snapshot(dm, acc).set_index('name')
    assert snap.loc['NVIDIA', 'qty'] == pytest.approx(0.3225) and snap.loc['Liquidità', 'value'] == pytest.approx(0.12)
    with pytest.raises(ValueError):
        add_purchase(dm, acc, 'X', 'X', 100.0, d1, from_account=None, qty=1)


def test_month_outlook_counts_commitments_and_expected_salary():
    from src.insights import month_outlook
    df = pd.DataFrame({
        'date': pd.to_datetime(['2026-11-03', '2026-11-05', '2026-11-10', '2026-11-25']),
        'amount': [-300.0, -100.0, 2300.0, -75.0],
        'category': ['Spesa', 'Svago', 'Stipendio', 'Fatture'],
        'type': ['Expense', 'Expense', 'Income', 'Expense'],
        'description': ['', '', '', 'Bolletta Luce'],
        'source_file': ['csv', 'csv', 'csv', 'pdf_import'],
        'account': ['C'] * 4,
    })
    commits = pd.DataFrame({'voce': ['Mutuo', 'Bolletta Luce'], 'data': pd.to_datetime(['2026-11-28', '2026-11-25']),
                            'importo': [390.0, 75.0], 'tipo': ['Ricorrente', 'Già registrata (data futura)']})
    o = month_outlook(df, commits, typical_variable=1000.0, typical_salary=2300.0, today='2026-11-16')
    assert o['speso'] == 400.0 and o['entrate'] == 2300.0 and o['stipendio_atteso'] == 0.0
    assert o['disponibile'] == pytest.approx(2300 - 400 - 465)
    # 14 giorni rimasti su 30 → 1000 × 14/30 ancora da spendere
    assert o['variabile_restante'] == pytest.approx(1000 * 14 / 30)
    assert o['risparmio_previsto'] == pytest.approx(o['disponibile'] - 1000 * 14 / 30)
    # più passano i giorni, meno variabile manca; l'ultimo giorno è zero
    o_end = month_outlook(df, commits, 1000.0, 2300.0, today='2026-11-30')
    assert o_end['variabile_restante'] == 0.0
    # stipendio non ancora arrivato: conteggiato come atteso
    o2 = month_outlook(df[df['category'] != 'Stipendio'], commits, 1000.0, 2300.0, today='2026-11-16')
    assert o2['stipendio_atteso'] == 2300.0 and o2['disponibile'] == pytest.approx(o['disponibile'])


def test_add_sale_then_buy_with_cash(dm):
    import datetime
    from src.investments import add_purchase, add_sale, latest_snapshot
    acc = 'Investimenti Revolut'
    d0 = datetime.date(2026, 11, 13)
    dm.save_investment_snapshot(d0, acc, [
        {'name': 'NVIDIA', 'yahoo': 'NVDA', 'qty': 0.3, 'value': 50.0, 'cost': 50.0, 'currency': 'USD'},
        {'name': 'STM', 'yahoo': 'SGM.DE', 'qty': 1.0, 'value': 40.0, 'cost': 45.0, 'currency': 'EUR'}])
    dm.add_transfer('Portafoglio', acc, 95.0, d0)
    d1 = datetime.date(2026, 11, 20)
    out = add_sale(dm, acc, 'NVDA', 0.3, 47.5, d1)
    assert out['gain'] == pytest.approx(-2.5)
    snap = latest_snapshot(dm, acc).set_index('name')
    assert 'NVIDIA' not in snap.index and snap.loc['Liquidità', 'value'] == pytest.approx(47.5)
    # il saldo del conto investimenti segue il portafoglio: 40 STM + 47.5 liquidità
    assert dm.get_account_balances()[acc] == pytest.approx(87.5)
    # compro Novo con la liquidità
    add_purchase(dm, acc, 'Novo Nordisk', 'NOVC.DE', 47.5, d1, from_account=None, price_eur=50.0)
    snap = latest_snapshot(dm, acc).set_index('name')
    assert snap.loc['Novo Nordisk', 'qty'] == pytest.approx(0.95) and snap.loc['Liquidità', 'value'] == pytest.approx(0)
    # vendita parziale con incasso su un altro conto
    out = add_sale(dm, acc, 'SGM.DE', 0.5, 25.0, d1, to_account='Portafoglio')
    assert out['cost_sold'] == pytest.approx(22.5) and out['gain'] == pytest.approx(2.5)
    snap = latest_snapshot(dm, acc).set_index('name')
    assert snap.loc['STM', 'qty'] == pytest.approx(0.5) and snap.loc['STM', 'cost'] == pytest.approx(22.5)
    bal = dm.get_account_balances()
    assert bal['Portafoglio'] == pytest.approx(-95 + 25) and bal[acc] == pytest.approx(20 + 47.5)
    with pytest.raises(ValueError):
        add_sale(dm, acc, 'SGM.DE', 5, 10.0, d1)
    with pytest.raises(ValueError):
        add_sale(dm, acc, 'SGM.DE', 0.1, 5.0, d0)


def test_already_bought_blocks_double_registration(dm):
    import datetime
    from src.investments import add_purchase, already_bought
    acc = 'Investimenti Revolut'
    d = datetime.date(2026, 12, 3)
    dm.save_investment_snapshot(datetime.date(2026, 11, 24), acc, [
        {'name': 'Liquidità', 'value': 2.0, 'cost': 2.0, 'is_cash': True, 'currency': 'EUR'}])
    assert already_bought(dm, acc, 'SpaceX', 'SPCX', 50.0, d) is None
    add_purchase(dm, acc, 'SpaceX', 'SPCX', 50.0, d, from_account='Portafoglio', price_eur=129.0)
    assert already_bought(dm, acc, 'SpaceX', 'SPCX', 50.0, d) == 'transfer'
    assert already_bought(dm, acc, 'SpaceX', 'SPCX', 20.0, d) == 'snapshot'
    assert already_bought(dm, acc, 'SpaceX', 'SPCX', 50.0, datetime.date(2026, 12, 4)) is None


def test_forecast_months_uses_fixed_variable_and_13th():
    from src.insights import forecast_months

    class FakeDM:
        def get_projected_recurring(self, end):
            return pd.DataFrame({'name': ['Mutuo', 'Mutuo', 'Stipendio'], 'amount': [-390.0, -390.0, 2000.0],
                                 'date': pd.to_datetime(['2026-11-28', '2026-12-28', '2026-12-10'])})

        def get_planned(self):
            return pd.DataFrame({'name': ['Bollo'], 'amount': [200.0], 'due_date': pd.to_datetime(['2027-01-15'])})

    cur = {'stipendio_atteso': 0.0, 'impegni': 390.0, 'variabile_restante': 500.0, 'risparmio_previsto': 100.0}
    fc = forecast_months(pd.DataFrame(), FakeDM(), months=3, today='2026-11-16', typical=(1000.0, 800.0, 1500.0),
                         income=2300.0, thirteenth=1800.0, start_liquidity=5000.0, current=cur)
    assert list(fc['fisse']) == [390.0, 390.0, 200.0]
    assert fc['entrate'].iloc[1] == 2300.0 + 1800.0 and fc['entrate'].iloc[2] == 2300.0
    assert fc['risparmio'].iloc[0] == -890.0                      # resto di novembre
    assert fc['risparmio'].iloc[1] == 4100.0 - 390.0 - 1000.0
    assert fc['liquidita'].iloc[-1] == 5000.0 + fc['risparmio'].sum()
    assert (fc['risparmio_min'] <= fc['risparmio']).all() and (fc['risparmio'] <= fc['risparmio_max']).all()


def test_month_outlook_expects_thirteenth_in_december():
    from src.insights import month_outlook
    df = pd.DataFrame({'date': pd.to_datetime(['2026-12-11']), 'amount': [2254.0], 'category': ['Stipendio'],
                       'type': ['Income'], 'description': [''], 'source_file': ['csv'], 'account': ['C']})
    empty = pd.DataFrame(columns=['voce', 'data', 'importo', 'tipo'])
    o = month_outlook(df, empty, 1000.0, 2300.0, today='2026-12-12', thirteenth=2113.0)
    assert o['stipendio_atteso'] == 2113.0 and o['tredicesima_attesa'] == 2113.0
    df2 = pd.concat([df, df.assign(date=pd.Timestamp('2026-12-19'), amount=2113.0)])
    assert month_outlook(df2, empty, 1000.0, 2300.0, today='2026-12-20', thirteenth=2113.0)['stipendio_atteso'] == 0.0


def test_backtest_months_uses_only_past_data():
    from src.insights import backtest_months
    rows = []
    for m in range(1, 13):
        rows.append({'date': pd.Timestamp(2026, m, 5), 'amount': 2000.0, 'category': 'Stipendio', 'type': 'Income',
                     'source_file': 'csv'})
        rows.append({'date': pd.Timestamp(2026, m, 6), 'amount': -400.0, 'category': 'Casa', 'type': 'Expense',
                     'source_file': 'Recurring'})
        rows.append({'date': pd.Timestamp(2026, m, 7), 'amount': -1000.0 if m < 11 else -1500.0, 'category': 'Spesa',
                     'type': 'Expense', 'source_file': 'csv'})
    df = pd.DataFrame(rows).assign(description='', account='C')
    bt = backtest_months(df, months=2, today='2026-12-15')
    assert list(bt['mese'].astype(str)) == ['2026-10', '2026-11']
    oct_, nov = bt.iloc[0], bt.iloc[1]
    assert oct_['risparmio_prev'] == 600.0 and oct_['risparmio'] == 600.0
    assert nov['variabili_prev'] == 1000.0 and nov['risparmio'] == 100.0 and nov['scarto'] == -500.0


def test_year_recovery_low_point_and_events():
    from src.insights import year_recovery
    rows = []
    for m in range(1, 7):
        rows.append({'date': pd.Timestamp(2026, m, 5), 'amount': 2000.0, 'category': 'Stipendio', 'type': 'Income', 'tags': []})
        rows.append({'date': pd.Timestamp(2026, m, 6), 'amount': -1800.0, 'category': 'Spesa', 'type': 'Expense', 'tags': []})
    rows.append({'date': pd.Timestamp(2026, 3, 9), 'amount': -1000.0, 'category': 'Viaggi', 'type': 'Expense', 'tags': ['viaggiony']})
    df = pd.DataFrame(rows).assign(description='', account='C', source_file='csv')
    r = year_recovery(df, today='2026-06-30', event_tags=['viaggiony'])
    assert r['low_month'] == 3 and r['low'] == -400.0 and r['now'] == 200.0 and r['recovered_pct'] == 100.0
    assert r['pace'] == 200.0 and r['events_total'] == 1000.0 and r['events'].iloc[0]['evento'] == 'viaggiony'


def test_tags_by_type():
    from src.insights import tags_by_type
    df = pd.DataFrame({
        'date': pd.to_datetime(['2026-01-05', '2026-02-05', '2026-03-05', '2025-03-05']),
        'amount': [-50.0, -30.0, -20.0, -10.0], 'type': ['Expense'] * 4,
        'category': ['Spesa alimentare'] * 4, 'tags': [['bennet', 'pizza'], ['lidl'], ['bennet'], ['bennet']],
        'description': '', 'account': 'C', 'source_file': 'csv'})
    s, years = tags_by_type(df, {'bennet': 'negozio', 'lidl': 'negozio'}, 'negozio', today='2026-06-01')
    b = s.set_index('tag').loc['bennet']
    assert b['totale'] == 80 and b['volte'] == 3 and b['ultimi_12_mesi'] == 70
    assert round(b['quota']) == 70 and 'pizza' not in set(s['tag'])
    assert years.loc['bennet', 2025] == 10


def test_search_mask():
    from src.insights import search_mask
    df = pd.DataFrame({'description': ['Fiori Vale', 'Fiori Cri', '', 'Pizza'],
                       'category': ['Regali', 'Regali', 'Regali', 'Mangiare e Bere'],
                       'tags': [['compleanno'], ['cri'], ['fiori', 'cri'], []]})
    assert list(search_mask(df, 'fiori')) == [True, True, True, False]
    assert list(search_mask(df, 'fiori -cri')) == [True, False, False, False]
    assert list(search_mask(df, '#cri')) == [False, True, True, False]
    assert list(search_mask(df, 'REGALI compleanno')) == [True, False, False, False]
    assert search_mask(df, '  ').all()
