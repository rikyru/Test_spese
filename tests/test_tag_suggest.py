import datetime
from src.tag_suggest import ordered_tags, suggest_from_text, similar_tags, active_event, with_active_event, top_for_category

TYPES = {'lidl': 'negozio', 'bennet': 'negozio', 'natale': 'occasione', 'cri': 'per chi', 'viaggiony': 'evento',
         'Recurring': 'tecnico'}
USAGE = [('Spesa alimentare', 'bennet', 10), ('Spesa alimentare', 'lidl', 3), ('Regali', 'lidl', 20),
         ('Regali', 'natale', 5), ('Regali', 'cri', 9), ('Mangiare e Bere', 'pizza', 7), ('Casa', 'Recurring', 50)]


def test_ordered_tags_by_category_and_group():
    g = ordered_tags(USAGE, 'Spesa alimentare', TYPES)
    assert g['Negozio'] == ['bennet', 'lidl'] and g['Per chi / occasione'] == ['cri', 'natale']
    assert g['Evento'] == ['viaggiony'] and g['Altro'] == ['pizza']        # tecnici esclusi
    assert ordered_tags(USAGE, 'Regali', TYPES)['Negozio'][0] == 'lidl'
    assert top_for_category(USAGE, 'Regali', TYPES)[:2] == ['lidl', 'cri']


def test_suggest_from_text_and_similar():
    known = set(TYPES) | {'pizza', 'fiori'}
    assert set(suggest_from_text("Regalo Natale per Cri", known, TYPES)) == {'natale', 'cri'}
    assert suggest_from_text("fiore per mamma", known, TYPES) == ['fiori']
    assert suggest_from_text("", known, TYPES) == []
    assert similar_tags('natal', known)[0] == 'natale'
    assert similar_tags('natale', known) == []


def test_active_event():
    rules = {'active_event': {'tag': 'viaggiogiappone', 'until': '2027-04-10'}}
    assert active_event(rules, datetime.date(2027, 4, 1)) == 'viaggiogiappone'
    assert active_event(rules, datetime.date(2027, 4, 11)) is None
    assert with_active_event(['sushi'], rules, datetime.date(2027, 4, 2)) == ['sushi', 'viaggiogiappone']
    assert with_active_event(['sushi'], rules, datetime.date(2027, 5, 2)) == ['sushi']
    assert active_event({}) is None
