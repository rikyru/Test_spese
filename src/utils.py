import pandas as pd
import re

# Tag di servizi in abbonamento (streaming/digitali). Fonte unica condivisa tra
# analisi e suggerimenti ricorrenti. Il tag generico 'abbonamento' NON è incluso:
# la regola lo assegna anche agli abbonamenti dei trasporti.
SUBSCRIPTION_TAGS = {
    'netflix', 'spotify', 'disney', 'disneyplus', 'disney+', 'dazn', 'nowtv', 'now tv',
    'prime', 'amazon prime', 'primevideo', 'plex', 'youtube', 'yt premium', 'sky',
    'infinity', 'apple music', 'applemusic', 'apple tv', 'appletv', 'icloud',
    'google one', 'google storage', 'gdrive', 'drive', 'adobe', 'paramount',
    'audible', 'xbox', 'game pass', 'playstation', 'psplus', 'crunchyroll', 'mubi',
}

# Conti VIRTUALI: rappresentano crediti/debiti (quote del partner, prestiti fatti),
# non denaro spendibile. Restano nel patrimonio netto ma NON nella liquidità.
VIRTUAL_ACCOUNTS = {'Partner', 'Prestiti'}

# Conti di INVESTIMENTO: valore di mercato, nel patrimonio ma non spendibili subito.
INVESTMENT_ACCOUNTS = {'Investimenti Revolut'}
INVESTMENT_CATEGORY = 'Variazione investimenti'

# Conti RISPARMIO con interessi: tasso annuo lordo % e tassazione % sugli interessi
DEFAULT_SAVINGS_ACCOUNTS = {'Risparmi Revolut': {'rate': 2.5, 'tax': 26.0}}
INTEREST_CATEGORY = 'Interessi'


def savings_accounts(rules):
    return rules.get('savings_accounts') or DEFAULT_SAVINGS_ACCOUNTS


def accrued_interest(balance, rate_pct, tax_pct, days):
    """Interessi netti maturati su `balance` in `days` giorni (capitalizzazione giornaliera)."""
    if balance <= 0 or days <= 0:
        return 0.0
    gross = balance * ((1 + rate_pct / 100) ** (days / 365) - 1)
    return gross * (1 - tax_pct / 100)


def liquid_balance(df):
    """Liquidità spendibile: somma dei saldi esclusi conti virtuali e investimenti."""
    if df is None or df.empty:
        return 0.0
    return float(df.loc[~df['account'].isin(VIRTUAL_ACCOUNTS | INVESTMENT_ACCOUNTS), 'amount'].sum())


def clean_currency(amount_str):
    """Ensures amount is a float."""
    if isinstance(amount_str, (float, int)):
        return float(amount_str)
    try:
        return float(str(amount_str).replace(',', '.'))
    except:
        return 0.0

def extract_tags(text):
    """Extracts hashtags from a string."""
    if not isinstance(text, str):
        return []
    return re.findall(r"#(\w+)", text)

def normalize_tags(tags_list):
    """Cleans and deduplicates a list of tags."""
    if not tags_list:
        return []
    # Split comma separated strings if any
    final_tags = []
    for t in tags_list:
        if isinstance(t, str):
            # Remove # if present for storage, or keep it? 
            # User seems to like #, let's keep them normalized as strings without # internally for cleaner matching, 
            # or keep # for display. Let's strip # for processing and add back for display if needed.
            # Actually user input "anche i campi con # eh" implies the input has #.
            # Let's standardize: lowercase, no #, unique.
            parts = t.replace('#', '').replace(',', ' ').split()
            final_tags.extend([p.lower() for p in parts])
    return sorted(list(set(final_tags)))


def clean_tags(tags):
    """Tag utente in minuscolo e senza doppioni (Mutuo = mutuo); il tag tecnico
    'Recurring' resta com'è."""
    tags = [str(t) for t in (tags.tolist() if hasattr(tags, 'tolist') else (tags or []))]
    keep = ['Recurring'] if 'Recurring' in tags else []
    return normalize_tags([t for t in tags if t != 'Recurring']) + keep
