"""Tipo di ogni tag: dove (negozio), cosa, per chi, occasione, evento, servizio,
tecnico. Serve a fare analisi per una dimensione alla volta (es. solo i negozi)
invece di mescolare tag di natura diversa.

I tipi scelti dall'utente stanno in rules['tag_types'] e vincono su quelli di
default qui sotto; i tag senza tipo valgono 'cosa'.
"""

TYPES = ['negozio', 'cosa', 'per chi', 'occasione', 'evento', 'servizio', 'tecnico']

TYPE_HELP = {
    'negozio': "dove compri (supermercato, catena, sito): analisi per visita e prezzo medio",
    'cosa': "cosa hai comprato o fatto (pizza, benzina, colazione)",
    'per chi': "a chi è destinata la spesa (cri, famiglia, amici)",
    'occasione': "perché (natale, compleanno, matrimonio)",
    'evento': "spesa straordinaria da tenere d'occhio a parte (viaggio, lavori): resta nelle medie",
    'servizio': "abbonamenti, utenze, rate e fornitori fissi",
    'tecnico': "usati dall'app (ricorrenti, prestiti, chiusure): nascosti dalle analisi",
}

_DEFAULTS = {
    'negozio': """acquaesapone aliexpress amazon amazonfresh bennet borello cantinaraitieri carrefour cisalfa conad
        crai decathlon dm eataly hm ikea ipercoop leroy lidl maisondumonde md mercato negoziocinese ovs pam penny
        piras sklum tecnomat tiger tigota uniqlo viridea vinted westwing zara macelleria ferramenta jlc""",
    'servizio': """abbonamento bill bollo carsharing chatgpt condominio conti dazn disney drive fastweb fibra gas
        iliad luce mobile mubi mutuo nowtv openai plex prime psicologa spotify tari macbook telefono piscina
        assicurazione dentista nutrizionista ottico ricaricaev affitto""",
    'per chi': "cri famiglia amici gabriella giusy zia ziagabry ziagiannina antonio",
    'occasione': "natale compleanno matrimonio capodanno carnevale secretsanta",
    'evento': "viaggiony andalo ristrutturazione madrid francia",
    'tecnico': """Recurring partner_paid diviso divisionespesa prestito restituzione chiusura investimenti
        investimento rimborsocri tredicesima cauzione""",
}
DEFAULT_TAG_TYPES = {t: k for k, v in _DEFAULTS.items() for t in v.split()}


def tag_types(rules=None):
    """Mappa completa tag → tipo (default + scelte dell'utente)."""
    out = dict(DEFAULT_TAG_TYPES)
    out.update((rules or {}).get('tag_types') or {})
    return out


def tag_type(tag, rules=None):
    return tag_types(rules).get(str(tag), 'cosa')


def event_tags(rules=None):
    """Tag evento: quelli di tipo 'evento' più l'eventuale vecchio elenco rules['event_tags']."""
    types = tag_types(rules)
    ev = [t for t, k in types.items() if k == 'evento']
    for t in (rules or {}).get('event_tags') or []:
        if t not in ev and types.get(t, 'evento') == 'evento':
            ev.append(t)
    return ev
