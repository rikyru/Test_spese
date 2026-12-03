import datetime
import pandas as pd
from src.ui.quick_entry import prepare_rows, find_duplicates


def test_prepare_rows_skips_empty_and_defaults():
    df = pd.DataFrame([
        {'Data': pd.Timestamp('2026-12-01'), 'Importo': 12.5, 'Tipo': 'Spesa', 'Categoria': 'Spesa', 'Tag': '#Coop',
         'Descrizione': 'pane', 'Conto': 'Revolut'},
        {'Data': None, 'Importo': -30.0, 'Tipo': None, 'Categoria': None, 'Tag': None, 'Descrizione': None,
         'Conto': None},                                        # riga aggiunta col "+"
        {'Data': pd.Timestamp('2026-12-01'), 'Importo': None, 'Tipo': 'Spesa', 'Categoria': None, 'Tag': None,
         'Descrizione': '', 'Conto': 'Revolut'},                 # riga vuota: ignorata
        {'Data': pd.Timestamp('2026-12-02'), 'Importo': 2000, 'Tipo': 'Entrata', 'Categoria': 'Stipendio',
         'Tag': None, 'Descrizione': '', 'Conto': 'Unicredit'},
    ])
    txs, errors = prepare_rows(df, 'Portafoglio', today=datetime.date(2026, 12, 3))
    assert errors == [] and len(txs) == 3
    assert txs[0]['tags'] == ['coop'] and txs[0]['ttype'] == 'Expense' and txs[0]['date'] == datetime.date(2026, 12, 1)
    assert txs[1]['amount'] == 30.0 and txs[1]['account'] == 'Portafoglio' and txs[1]['category'] is None
    assert txs[1]['date'] == datetime.date(2026, 12, 3)
    assert txs[2]['ttype'] == 'Income'


def test_prepare_rows_flags_missing_amount():
    df = pd.DataFrame([{'Data': pd.Timestamp('2026-12-01'), 'Importo': None, 'Tipo': 'Spesa', 'Categoria': 'Bar',
                        'Tag': None, 'Descrizione': 'caffè', 'Conto': 'X'}])
    txs, errors = prepare_rows(df, 'X')
    assert txs == [] and len(errors) == 1


def test_find_duplicates():
    existing = pd.DataFrame({'date': pd.to_datetime(['2026-12-01']), 'amount': [-12.5], 'account': ['Revolut']})
    txs = [{'date': datetime.date(2026, 12, 1), 'amount': 12.5, 'ttype': 'Expense', 'account': 'Revolut'},
           {'date': datetime.date(2026, 12, 1), 'amount': 12.5, 'ttype': 'Expense', 'account': 'Altro'}]
    assert find_duplicates(txs, existing) == [0]
