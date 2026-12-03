import datetime
from src.ui.quick_add import check_entry, match_existing, clean_tag

T = datetime.date(2026, 12, 3)


def test_match_existing_reuses_case_insensitive():
    assert match_existing("  spesa ", ['Spesa', 'Bar']) == 'Spesa'
    assert match_existing("Palestra  nuova", ['Spesa']) == 'Palestra nuova'


def test_clean_tag():
    assert clean_tag(' #Vacanze 2026 ') == 'vacanze2026'


def test_check_entry():
    assert check_entry(None, T, 'Spesa', today=T)[0]                      # importo mancante
    assert check_entry(12.5, T, '', today=T)[0]                           # nuova categoria senza nome
    assert check_entry(12.5, T, 'Spesa', typical=20, today=T) == ([], [])
    errs, sus = check_entry(1250, T, 'Spesa', typical=20, today=T)       # virgola sbagliata
    assert not errs and sus
    assert check_entry(12.5, datetime.date(2025, 1, 1), 'Spesa', today=T)[1]
