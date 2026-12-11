"""Aiuti per mettere i tag giusti quando si segna una spesa: tag ordinati per
categoria, suggerimenti dalla descrizione, tag simili (contro i doppioni) ed
evento in corso aggiunto in automatico."""
import difflib
import re
import datetime

from src.tag_types import tag_types

PICKER_GROUPS = [('Negozio', ('negozio',)), ('Per chi / occasione', ('per chi', 'occasione')),
                 ('Evento', ('evento',)), ('Altro', ('cosa', 'servizio'))]


def tag_usage(dm):
    """Uso dei tag: lista di (categoria, tag, volte), solo spese e tag non tecnici."""
    try:
        return dm.con.execute("""SELECT category, tag, count(*) FROM (SELECT category, unnest(tags) AS tag
                                 FROM transactions WHERE type IN ('Expense', 'Income')) GROUP BY 1, 2""").fetchall()
    except Exception:
        return []


def ordered_tags(usage, category=None, types=None):
    """Tag per gruppo del selettore, i più usati con `category` per primi, poi i
    più usati in generale. Ritorna {gruppo: [tag]} (i tecnici esclusi)."""
    types = types or {}
    tot, in_cat = {}, {}
    for cat, tag, n in usage:
        tot[tag] = tot.get(tag, 0) + n
        if category and cat == category:
            in_cat[tag] = in_cat.get(tag, 0) + n
    for t in types:              # anche i tag con tipo ma non ancora usati
        tot.setdefault(t, 0)
    out = {}
    for label, kinds in PICKER_GROUPS:
        tags = [t for t in tot if types.get(t, 'cosa') in kinds]
        out[label] = sorted(tags, key=lambda t: (-in_cat.get(t, 0), -tot[t], t))
    return out


def top_for_category(usage, category, types=None, n=6):
    """I tag più usati con la categoria (per i suggerimenti rapidi)."""
    types = types or {}
    c = sorted(((t, k) for cat, t, k in usage if cat == category and types.get(t, 'cosa') != 'tecnico'),
               key=lambda x: -x[1])
    return [t for t, _ in c[:n]]


def suggest_from_text(text, known, types=None):
    """Tag esistenti che compaiono come parola nella descrizione (≥3 lettere,
    anche al plurale/singolare semplice), esclusi i tecnici."""
    types = types or {}
    words = set(re.findall(r"[a-zà-ù0-9]+", str(text or '').lower()))
    roots = {w[:-1] for w in words if len(w) >= 5}      # fiore/fiori, regalo/regali
    out = []
    for t in known:
        tl = str(t).lower()
        if len(tl) >= 3 and types.get(t, 'cosa') != 'tecnico' and (tl in words or (len(tl) >= 5 and tl[:-1] in roots)):
            out.append(t)
    return out


def similar_tags(new, existing, cutoff=0.8):
    """Tag esistenti quasi uguali a `new` (refusi, plurali): es. natal → natale."""
    new = str(new or '').lower()
    if not new or new in existing:
        return []
    close = difflib.get_close_matches(new, list(existing), n=3, cutoff=cutoff)
    pref = [e for e in existing if len(new) >= 4 and (e.startswith(new) or new.startswith(e)) and e not in close]
    return close + pref[:2]


def active_event(rules, today=None):
    """Tag dell'evento in corso (rules['active_event'] = {'tag', 'until'}), o None se
    non impostato o scaduto."""
    ev = (rules or {}).get('active_event') or {}
    tag = ev.get('tag')
    if not tag:
        return None
    until = ev.get('until')
    today = today or datetime.date.today()
    if until:
        try:
            if datetime.date.fromisoformat(str(until)) < today:
                return None
        except ValueError:
            pass
    return tag


def with_active_event(tags, rules, date=None):
    """Aggiunge il tag dell'evento in corso (se c'è e la data non è oltre la fine)."""
    tag = active_event(rules, date if isinstance(date, datetime.date) else None)
    tags = list(tags or [])
    if tag and tag not in tags:
        tags.append(tag)
    return tags


__all__ = ['tag_types', 'PICKER_GROUPS', 'tag_usage', 'ordered_tags', 'top_for_category', 'suggest_from_text',
           'similar_tags', 'active_event', 'with_active_event']
