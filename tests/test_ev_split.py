"""Quota ricarica Golf nelle bollette luce Octopus."""
import datetime as dt
import io
import json
from unittest.mock import patch, MagicMock

import pandas as pd
import pytest

from src import ev_split
from src.ev_split import EVSplitError

# Righe come le estrae pdfplumber dalla bolletta Octopus di novembre 2026 (pagine 1 e 2).
PAGE1 = """BOLLETTA LUCE | Codice Fornitura:
I tuoi dati La tua bolletta di Novembre 2026
KE-26-B9EA003F-012
PERIODO DI RIFERIMENTO: dal 01/11/2026 al 30/11/2026
CONSUMO FATTURATO: 332 kWh
NOME OFFERTA: Octopus Fissa 24M v7 INFORMAZIONI O RECLAMI"""
PAGE2 = """BOLLETTA LUCE | Codice Fornitura:
332 kWh x 0,22 €/kWh 73,70 €
TOTALE BOLLETTA 103,65 €
TOTALE DA PAGARE 103,65 €"""


class TestParseOctopusLuce:
    def test_reads_number_period_kwh_total(self):
        b = ev_split.parse_octopus_luce(PAGE1 + "\n" + PAGE2)
        assert b == {"numero": "KE-26-B9EA003F-012", "dal": dt.date(2026, 11, 1), "al": dt.date(2026, 11, 30),
                     "kwh": 332.0, "totale": 103.65}

    def test_thousands_separator(self):
        b = ev_split.parse_octopus_luce(PAGE1.replace("332 kWh", "1.332 kWh") + "\nTOTALE DA PAGARE 1.103,65 €")
        assert b["kwh"] == 1332.0 and b["totale"] == 1103.65

    def test_gas_bill_is_not_luce(self):
        assert ev_split.parse_octopus_luce(PAGE1.replace("BOLLETTA LUCE", "BOLLETTA GAS").replace("KE-", "KG-")) is None

    def test_other_supplier_is_none(self):
        assert ev_split.parse_octopus_luce("Enel Energia\nTotale da pagare 50,00 €") is None

    def test_missing_field_is_none(self):
        assert ev_split.parse_octopus_luce(PAGE1) is None  # niente totale


def _daily(start, values):
    return {start + dt.timedelta(i): v for i, v in enumerate(values)}


class TestGolfShare:
    def test_sums_period_and_uses_average_price(self):
        bill = {"dal": dt.date(2026, 11, 1), "al": dt.date(2026, 11, 3), "kwh": 100.0, "totale": 30.0}
        daily = _daily(dt.date(2026, 10, 31), [9.0, 5.0, 0.0, 7.5, 4.0])  # 31/10 e 4/11 fuori periodo
        s = ev_split.golf_share(daily, bill)
        assert s["golf_kwh"] == 12.5
        assert s["prezzo"] == 0.3
        assert s["quota"] == 3.75
        assert s["mancanti"] == []

    def test_reports_missing_days_without_scaling(self):
        bill = {"dal": dt.date(2026, 11, 1), "al": dt.date(2026, 11, 3), "kwh": 100.0, "totale": 30.0}
        s = ev_split.golf_share(_daily(dt.date(2026, 11, 1), [5.0]), bill)
        assert s["golf_kwh"] == 5.0
        assert s["mancanti"] == [dt.date(2026, 11, 2), dt.date(2026, 11, 3)]

    def test_quota_never_exceeds_total(self):
        bill = {"dal": dt.date(2026, 11, 1), "al": dt.date(2026, 11, 1), "kwh": 10.0, "totale": 3.0}
        assert ev_split.golf_share({dt.date(2026, 11, 1): 50.0}, bill)["quota"] == 3.0


class TestFetchGolfDaily:
    def _resp(self, payload):
        r = MagicMock()
        r.__enter__.return_value = io.BytesIO(json.dumps(payload).encode())
        return r

    def test_parses_sensor_attributes(self):
        payload = {"state": "2026-12-13", "attributes": {"giorni": {"2026-12-12": 3.4, "2026-12-13": 0}}}
        with patch("urllib.request.urlopen", return_value=self._resp(payload)) as u:
            d = ev_split.fetch_golf_daily("http://ha:8123", "tok")
        assert d == {dt.date(2026, 12, 12): 3.4, dt.date(2026, 12, 13): 0.0}
        req = u.call_args[0][0]
        assert req.full_url == "http://ha:8123/api/states/sensor.quota_golf_giornaliera"
        assert req.get_header("Authorization") == "Bearer tok"

    def test_missing_config_raises(self):
        with pytest.raises(EVSplitError, match="HA_TOKEN"):
            ev_split.fetch_golf_daily("http://ha:8123", "")

    def test_network_error_raises_without_token_in_message(self):
        with patch("urllib.request.urlopen", side_effect=OSError("boom")):
            with pytest.raises(EVSplitError) as e:
                ev_split.fetch_golf_daily("http://ha:8123", "segreto123")
        assert "segreto123" not in str(e.value)

    def test_unavailable_sensor_raises(self):
        with patch("urllib.request.urlopen", return_value=self._resp({"state": "unavailable", "attributes": {}})):
            with pytest.raises(EVSplitError):
                ev_split.fetch_golf_daily("http://ha:8123", "tok")


class TestSplitRows:
    BILL = {"numero": "KE-26-B9EA003F-012", "dal": dt.date(2026, 11, 1), "al": dt.date(2026, 11, 30),
            "kwh": 332.0, "totale": 103.65}

    def test_two_rows_sum_to_total_and_ev_is_not_shared(self):
        luce, ev = ev_split.split_amounts(103.65, 43.55)
        assert (luce, ev) == (60.10, 43.55)
        note = ev_split.note_text(self.BILL, 139.5, 0.3122, 43.55)
        assert "KE-26-B9EA003F-012" in note and "139.5 kWh" in note and "43.55" in note

    def test_ev_tags_avoid_shared_tags(self):
        from src.partner_share import partner_share
        conf = {"rules": [{"type": "tag", "match": "luce", "my_share": 50}], "default_share_pct": 50}
        assert partner_share(ev_split.EV_CATEGORY, ev_split.EV_TAGS, conf) == 0.0
        assert "luce" not in ev_split.EV_DESCRIPTION.lower()  # auto_tag_from_description aggiungerebbe 'luce'


class TestInsertKeepsNotes:
    def test_process_and_insert_persists_notes(self, tmp_path):
        from src.data_manager import DataManager
        with patch('src.data_manager.RulesEngine') as MockRules:
            eng = MagicMock()
            eng.apply_rules.side_effect = lambda df, **kw: df
            eng.apply_history_rules.side_effect = lambda df: df
            eng.auto_tag_from_description.side_effect = lambda df: df
            MockRules.return_value = eng
            dm = DataManager(db_path=str(tmp_path / "t.duckdb"))
        row = pd.DataFrame([{'date': pd.Timestamp('2026-12-07'), 'amount': -43.55, 'currency': 'EUR', 'account': 'C',
                             'category': 'Trasporti', 'tags': ['ricarica_ev'], 'description': 'Ricarica EV Golf',
                             'type': 'Expense', 'necessity': 'Need', 'notes': 'nota di prova'}])
        dm._process_and_insert(row, 'pdf_import')
        plain = row.drop(columns=['notes']).assign(description='senza nota')
        dm._process_and_insert(plain, 'pdf_import')
        got = dict(dm.con.execute("SELECT description, notes FROM transactions").fetchall())
        assert got == {'Ricarica EV Golf': 'nota di prova', 'senza nota': None}
