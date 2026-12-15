import duckdb
import pandas as pd
import zipfile
import json
import os
import uuid
from .utils import clean_currency, normalize_tags, clean_tags
from .rules_engine import RulesEngine

# Frequenze ricorrenti -> passo in mesi (Weekly gestito a parte)
FREQ_MONTHS = {'Monthly': 1, 'Bimonthly': 2, 'Quarterly': 3, 'Yearly': 12}


def advance_date(d, frequency):
    """Avanza una data secondo la frequenza della ricorrente."""
    import datetime as _dt
    from dateutil.relativedelta import relativedelta
    if frequency == 'Weekly':
        return d + _dt.timedelta(weeks=1)
    return d + relativedelta(months=FREQ_MONTHS.get(frequency, 1))


class DataManager:
    def __init__(self, db_path=None):
        if db_path is None:
            # Check if finance_data folder exists, otherwise use root
            default_path = "finance_data/finance.duckdb" if os.path.exists("finance_data") else "finance.duckdb"
            db_path = os.getenv("DB_PATH", default_path)
        self.db_path = db_path
        self.con = duckdb.connect(db_path)
        self.rules_engine = RulesEngine()
        self.setup_db()

    def auto_backup(self, max_keep=14):
        """
        Crea un backup ZIP giornaliero in <cartella_dati>/backups (uno al giorno),
        mantenendo solo gli ultimi `max_keep`. Ritorna il path se creato adesso,
        altrimenti None (backup di oggi già presente).
        """
        import glob
        import datetime
        data_dir = os.path.dirname(self.db_path) or '.'
        bdir = os.path.join(data_dir, 'backups')
        try:
            os.makedirs(bdir, exist_ok=True)
        except Exception:
            return None
        today = datetime.date.today().strftime('%Y%m%d')
        fname = os.path.join(bdir, f'finance_backup_{today}.zip')
        created = None
        if not os.path.exists(fname):
            try:
                data = self.export_backup_zip()
                with open(fname, 'wb') as f:
                    f.write(data)
                created = fname
            except Exception:
                return None
        # Rotazione: tieni solo gli ultimi max_keep
        try:
            files = sorted(glob.glob(os.path.join(bdir, 'finance_backup_*.zip')))
            for old in files[:-max_keep]:
                try:
                    os.remove(old)
                except Exception:
                    pass
        except Exception:
            pass
        return created

    def list_backups(self):
        """Ritorna la lista dei backup automatici disponibili (path, ordinati recenti prima)."""
        import glob
        data_dir = os.path.dirname(self.db_path) or '.'
        bdir = os.path.join(data_dir, 'backups')
        try:
            return sorted(glob.glob(os.path.join(bdir, 'finance_backup_*.zip')), reverse=True)
        except Exception:
            return []

    def add_planned(self, name, amount, due_date, category=None):
        """Aggiunge una spesa in programma (una-tantum nota)."""
        self.con.execute(
            "INSERT INTO planned_expenses (id, name, amount, due_date, category) VALUES (uuid(), ?, ?, ?, ?)",
            [name, abs(float(amount)), due_date, category]
        )
        return True

    def get_planned(self):
        """Ritorna le spese in programma ordinate per data."""
        try:
            return self.con.execute("SELECT * FROM planned_expenses ORDER BY due_date").df()
        except Exception:
            return pd.DataFrame(columns=['id', 'name', 'amount', 'due_date', 'category'])

    def delete_planned(self, pid):
        self.con.execute("DELETE FROM planned_expenses WHERE id = ?", [pid])
        return True

    def add_partner_paid_expense(self, name, partner_amount, category, date,
                                 my_share_pct, account='Partner', extra_tags=None):
        """
        Registra una spesa CONDIVISA pagata dal partner. Salva SOLO la tua quota
        come tua spesa (categoria reale, conto virtuale 'Partner' così non intacca
        la liquidità dei tuoi conti reali) con tag 'partner_paid'. Il saldo negativo
        del conto 'Partner' rappresenta quanto devi al partner.
        Ritorna la tua quota registrata.
        """
        my_amount = abs(float(partner_amount)) * (float(my_share_pct) / 100.0)
        if my_amount <= 0:
            return 0.0
        tags = ['diviso', 'partner_paid'] + list(extra_tags or [])
        nec = self._necessity_from_rules(category, tags)
        self.con.execute("""
            INSERT INTO transactions
                (id, date, amount, currency, account, category, tags, description,
                 type, source_file, original_description, necessity)
            VALUES (uuid(), ?, ?, 'EUR', ?, ?, ?, ?, 'Expense', 'partner_paid', ?, ?)
        """, [date, -my_amount, account, category, tags, name, name, nec])
        return my_amount

    def add_transfer(self, from_account, to_account, amount, date, description='',
                     tag=None, source='manual_transfer'):
        """
        Registra un trasferimento tra due conti come coppia Outgoing/Incoming
        Transfer (netto zero, escluso da entrate/spese reali). `tag`/`source`
        permettono di marcarlo (es. prestiti).
        """
        if not from_account or not to_account or from_account == to_account:
            return False
        amt = abs(float(amount))
        if amt <= 0:
            return False
        desc = description or f"Trasferimento {from_account} → {to_account}"
        tags = [tag] if tag else []
        self.con.execute("""
            INSERT INTO transactions
                (id, date, amount, currency, account, category, tags, description,
                 type, source_file, original_description, necessity)
            VALUES (uuid(), ?, ?, 'EUR', ?, 'Trasferimento', ?, ?,
                    'Outgoing Transfer', ?, ?, 'Need')
        """, [date, -amt, from_account, tags, desc, source, desc])
        self.con.execute("""
            INSERT INTO transactions
                (id, date, amount, currency, account, category, tags, description,
                 type, source_file, original_description, necessity)
            VALUES (uuid(), ?, ?, 'EUR', ?, 'Trasferimento', ?, ?,
                    'Incoming Transfer', ?, ?, 'Need')
        """, [date, amt, to_account, tags, desc, source, desc])
        return True

    def add_loan(self, name, amount, from_account, date, to_partner=False):
        """Presti dei soldi: escono dal conto verso un conto virtuale (credito).
        Se `to_partner`, va sul conto 'Partner' così entra nel dovuto del partner;
        altrimenti sul conto 'Prestiti'. Non è una spesa: rientrerà con la restituzione."""
        dest = 'Partner' if to_partner else 'Prestiti'
        return self.add_transfer(from_account, dest, amount, date,
                                 description=f"Prestato: {name}", tag='prestito', source='loan')

    def repay_loan(self, name, amount, to_account, date, from_partner=False):
        """Ti restituiscono un prestito: i soldi rientrano dal conto virtuale al conto reale."""
        src = 'Partner' if from_partner else 'Prestiti'
        return self.add_transfer(src, to_account, amount, date,
                                 description=f"Restituito: {name}", tag='restituzione', source='loan_repay')

    def get_loans_ledger(self, account='Prestiti'):
        """Movimenti del conto crediti (prestiti dati e restituzioni ricevute)."""
        try:
            return self.con.execute("""
                SELECT id, date, description, amount, source_file, account
                FROM transactions WHERE account = ?
                  AND source_file IN ('loan', 'loan_repay')
                ORDER BY date DESC
            """, [account]).df()
        except Exception:
            return pd.DataFrame(columns=['id', 'date', 'description', 'amount', 'source_file', 'account'])

    def move_loan_to_partner(self, tx_id):
        """Sposta un prestito generico (leg sul conto 'Prestiti') sul conto 'Partner',
        così entra nel dovuto del partner. Non tocca la leg del conto reale."""
        self.con.execute(
            "UPDATE transactions SET account = 'Partner' WHERE id = ? AND account = 'Prestiti'",
            [tx_id]
        )
        return True

    def get_partner_loans_detail(self):
        """Righe dei prestiti col partner (movimenti su conto 'Partner', source
        loan/loan_repay) con colonna 'name' (nome del prestito)."""
        try:
            df = self.con.execute("""
                SELECT id, date, description, amount, source_file FROM transactions
                WHERE account = 'Partner' AND source_file IN ('loan', 'loan_repay')
                ORDER BY date
            """).df()
        except Exception:
            return pd.DataFrame(columns=['id', 'date', 'description', 'amount', 'source_file', 'name'])
        if not df.empty:
            df['name'] = (df['description'].astype(str)
                          .str.replace('Prestato: ', '', regex=False)
                          .str.replace('Restituito: ', '', regex=False))
        return df

    def get_partner_loan_balance(self):
        """Saldo APERTO dei prestiti col partner (all-time): + prestato al partner
        − restituito dal partner. Resta dovuto finché non viene restituito, a
        prescindere dal mese. Da sommare al dovuto del partner."""
        try:
            res = self.con.execute("""
                SELECT COALESCE(SUM(amount), 0) FROM transactions
                WHERE account = 'Partner' AND source_file IN ('loan', 'loan_repay')
            """).fetchone()
            return float(res[0]) if res else 0.0
        except Exception:
            return 0.0

    def setup_db(self):
        self.con.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                date DATE,
                amount DOUBLE,
                currency VARCHAR,
                account VARCHAR,
                category VARCHAR,
                tags VARCHAR[],
                description VARCHAR,
                type VARCHAR,
                source_file VARCHAR,
                original_description VARCHAR,
                necessity VARCHAR,
                id VARCHAR DEFAULT uuid()
            )
        """)
        
        # Recurring Expenses Table
        self.con.execute("""
            CREATE TABLE IF NOT EXISTS recurring_expenses (
                id VARCHAR DEFAULT uuid(),
                name VARCHAR,
                amount DOUBLE,
                category VARCHAR,
                account VARCHAR,
                frequency VARCHAR, -- 'Monthly', 'Yearly', 'Weekly'
                next_date DATE,
                description VARCHAR,
                tags VARCHAR[],
                remaining_installments INTEGER,
                end_date DATE
            )
        """)

        # Spese in programma (una-tantum note: condominio residuo, revisione caldaia, ecc.)
        self.con.execute("""
            CREATE TABLE IF NOT EXISTS planned_expenses (
                id VARCHAR DEFAULT uuid(),
                name VARCHAR,
                amount DOUBLE,
                due_date DATE,
                category VARCHAR,
                created_at TIMESTAMP DEFAULT now()
            )
        """)

        # Investimenti: fotografie del portafoglio (da screenshot) e cache dei prezzi
        self.con.execute("""
            CREATE TABLE IF NOT EXISTS investment_snapshots (
                snapshot_date DATE, account VARCHAR, name VARCHAR, symbol VARCHAR, yahoo VARCHAR,
                qty DOUBLE, price DOUBLE, currency VARCHAR, value DOUBLE, pct DOUBLE, cost DOUBLE,
                is_cash BOOLEAN DEFAULT FALSE, created_at TIMESTAMP DEFAULT now()
            )
        """)
        self.con.execute("""
            CREATE TABLE IF NOT EXISTS price_cache (
                yahoo VARCHAR PRIMARY KEY, price DOUBLE, currency VARCHAR, fetched_at TIMESTAMP
            )
        """)

        # Registro delle chiusure conti mensili (saldo app vs reale per conto)
        self.con.execute("""
            CREATE TABLE IF NOT EXISTS account_closings (
                closing_date DATE, account VARCHAR,
                app_balance DOUBLE, real_balance DOUBLE, diff DOUBLE,
                details VARCHAR, created_at TIMESTAMP DEFAULT now()
            )
        """)

        # Buste paga caricate (una riga per busta: mese + tipo)
        self.con.execute("""
            CREATE TABLE IF NOT EXISTS payslips (
                period_key VARCHAR PRIMARY KEY,
                year INTEGER, month INTEGER, kind VARCHAR,
                netto DOUBLE, competenze DOUBLE, trattenute DOUBLE, paga_base DOUBLE,
                inps DOUBLE, imponibile_irpef DOUBLE, irpef_lorda DOUBLE, detrazioni DOUBLE,
                ritenute_irpef DOUBLE, addizionali DOUBLE, rimborso_730 DOUBLE,
                trasferte DOUBLE, premi DOUBLE, benefit DOUBLE, benefit_tassati DOUBLE,
                voci VARCHAR, filename VARCHAR,
                uploaded_at TIMESTAMP DEFAULT now()
            )
        """)
        for col, typ in [('minimo', 'DOUBLE'), ('scatti', 'DOUBLE'), ('edr', 'DOUBLE'),
                         ('superminimo', 'DOUBLE'), ('livello', 'VARCHAR'), ('prossimo_scatto', 'VARCHAR')]:
            self.con.execute(f"ALTER TABLE payslips ADD COLUMN IF NOT EXISTS {col} {typ}")

        # Migration: Ensure necessity/id column exists (for existing DBs)
        try:
            columns = self.con.execute("PRAGMA table_info(transactions)").fetchall()
            col_names = [c[1] for c in columns]
            
            if 'necessity' not in col_names:
                self.con.execute("ALTER TABLE transactions ADD COLUMN necessity VARCHAR")
                
            if 'id' not in col_names:
                self.con.execute("ALTER TABLE transactions ADD COLUMN id VARCHAR")
                self.con.execute("UPDATE transactions SET id = uuid() WHERE id IS NULL")

            if 'notes' not in col_names:
                self.con.execute("ALTER TABLE transactions ADD COLUMN notes VARCHAR")

        except Exception as e:
            print(f"Migration error: {e}")

        # Migration: Ensure new recurring columns exist
        try:
            columns = self.con.execute("PRAGMA table_info(recurring_expenses)").fetchall()
            col_names = [c[1] for c in columns]
            
            if 'description' not in col_names:
                self.con.execute("ALTER TABLE recurring_expenses ADD COLUMN description VARCHAR")
            if 'tags' not in col_names:
                self.con.execute("ALTER TABLE recurring_expenses ADD COLUMN tags VARCHAR[]")
            if 'remaining_installments' not in col_names:
                self.con.execute("ALTER TABLE recurring_expenses ADD COLUMN remaining_installments INTEGER")
            if 'end_date' not in col_names:
                self.con.execute("ALTER TABLE recurring_expenses ADD COLUMN end_date DATE")
            if 'installments_total' not in col_names:
                self.con.execute("ALTER TABLE recurring_expenses ADD COLUMN installments_total INTEGER")
        except Exception as e:
            print(f"Recurring Migration error: {e}")

    # ... (ingest_zip and other methods remain)

    def add_recurring(self, name, amount, category, account, frequency, start_date, description, tags, installments=None, end_date=None, installments_total=None):
        # Se non specificato, il totale rate parte da quelle rimanenti (paid=0)
        if installments_total is None and installments is not None:
            installments_total = installments
        tags = clean_tags(tags)
        self.con.execute("""
            INSERT INTO recurring_expenses (name, amount, category, account, frequency, next_date, description, tags, remaining_installments, end_date, installments_total)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, [name, amount, category, account, frequency, start_date, description, tags, installments, end_date, installments_total])

    def update_recurring(self, rec_id, **kwargs):
        """
        Updates a recurring expense. kwargs keys must match column names.
        """
        if not kwargs:
            return
        if 'tags' in kwargs:
            kwargs['tags'] = clean_tags(kwargs['tags'])

        set_parts = []
        values = []
        
        valid_cols = {'name', 'amount', 'category', 'account', 'frequency', 'next_date', 'description', 'tags', 'remaining_installments', 'end_date', 'installments_total'}
        
        for k, v in kwargs.items():
            if k in valid_cols:
                set_parts.append(f"{k} = ?")
                values.append(v)
                
        if not set_parts:
            return
            
        values.append(rec_id)
        q = f"UPDATE recurring_expenses SET {', '.join(set_parts)} WHERE id = ?"
        self.con.execute(q, values)

    def get_recurring(self):
        return self.con.execute("SELECT * FROM recurring_expenses ORDER BY next_date").df()

    def get_subscription_suggestions(self, min_payments=3):
        """
        Suggerisce possibili abbonamenti da aggiungere alle ricorrenti.

        Per ogni tag di servizio (Spotify, Drive, ...) non ancora configurato né
        ignorato, con almeno `min_payments` pagamenti:
          - rileva la FREQUENZA dalla cadenza recente (ultimi 4 intervalli):
            > 150gg = Yearly, < 12gg = Weekly, altrimenti Monthly;
          - stima l'IMPORTO dall'ultimo pagamento (prezzo attuale);
          - scarta gli abbonamenti INATTIVI, cioè senza pagamenti recenti rispetto
            all'ultima data presente nei dati (non a "oggi", così l'assenza di
            import recenti non falsa il calcolo).
        Ritorna dict {tag, frequency, amount, n, last, category, account}.
        """
        from .utils import SUBSCRIPTION_TAGS
        import statistics
        try:
            df = self.con.execute("""
                SELECT lower(unnest(tags)) AS tag, date, amount, category
                FROM transactions WHERE type = 'Expense'
            """).df()
        except Exception:
            return []
        if df.empty:
            return []
        df = df[df['tag'].isin(SUBSCRIPTION_TAGS)]
        if df.empty:
            return []
        df['date'] = pd.to_datetime(df['date'])

        # Riferimento = ultima data presente nei dati (freshness), non oggi
        try:
            ref = pd.to_datetime(self.con.execute("SELECT max(date) FROM transactions").fetchone()[0])
        except Exception:
            ref = df['date'].max()

        rec = self.get_recurring()
        rec_names = ' '.join(rec['name'].astype(str).str.lower().tolist()) if not rec.empty else ''
        ignored = set(str(t).lower() for t in
                      (self.rules_engine.rules.get('ignored_subscription_suggestions', []) or []))
        main_wallet = self.get_main_wallet() or 'Contanti'

        suggestions = []
        for tag, g in df.groupby('tag'):
            if tag in ignored:
                continue
            if tag and tag in rec_names:      # già configurato (match sottostringa)
                continue
            g = g.sort_values('date')
            if len(g) < min_payments:
                continue
            dates = list(g['date'])
            intervals = [(dates[i + 1] - dates[i]).days for i in range(len(dates) - 1)]
            recent = intervals[-4:]
            med = int(statistics.median(recent)) if recent else 30
            days_since = (ref - dates[-1]).days

            if med > 150:
                freq = 'Yearly'
            elif med < 12:
                freq = 'Weekly'
            else:
                freq = 'Monthly'
            period = {'Yearly': 365, 'Monthly': 30, 'Weekly': 7}[freq]
            if days_since > period * 1.6 + 25:      # nessun pagamento recente = inattivo
                continue

            cat_mode = g['category'].mode()
            category = cat_mode.iloc[0] if not cat_mode.empty else 'Intrattenimento'
            suggestions.append({
                'tag': tag,
                'frequency': freq,
                'amount': round(float(abs(g['amount'].iloc[-1])), 2),
                'n': int(len(g)),
                'last': str(dates[-1].date()),
                'category': category,
                'account': main_wallet,
            })
        return sorted(suggestions, key=lambda x: x['last'], reverse=True)

    def get_recurring_candidates(self, min_months=4, max_cv=0.35):
        """
        Rileva spese inserite MANUALMENTE con cadenza regolare e importo stabile,
        non ancora tra le ricorrenti e non ignorate: candidate a diventare ricorrenti.
        Ritorna dict {key, source, frequency, amount, months, category, account}.
        """
        import statistics
        from .utils import SUBSCRIPTION_TAGS
        try:
            rdf = self.con.execute("""
                SELECT description, category, amount, date, tags, source_file
                FROM transactions WHERE type = 'Expense'
            """).df()
        except Exception:
            return []
        if rdf.empty:
            return []
        rdf['date'] = pd.to_datetime(rdf['date'])
        rdf = rdf[~rdf['source_file'].isin(['Recurring', 'reconcile', 'manual_transfer'])]
        rdf = rdf[rdf['category'].astype('string').fillna('').str.lower() != 'trasferimento']
        rdf['abs'] = rdf['amount'].abs()
        if rdf.empty:
            return []

        rec = self.get_recurring()
        rec_names = ' '.join(rec['name'].astype(str).str.lower().tolist()) if not rec.empty else ''
        ignored = set(str(x).lower() for x in
                      (self.rules_engine.rules.get('ignored_recurring_candidates', []) or []))
        main_wallet = self.get_main_wallet() or 'Contanti'

        def _freq(iv):
            if iv <= 45: return 'Monthly'
            if iv <= 75: return 'Bimonthly'
            if iv <= 110: return 'Quarterly'
            return 'Yearly'

        def _analyze(g):
            g = g.sort_values('date')
            n_months = g['date'].dt.to_period('M').nunique()
            if n_months < min_months:
                return None
            amts = g['abs']
            if amts.mean() <= 0:
                return None
            cv = (amts.std() / amts.mean()) if len(amts) > 1 else 0
            if cv > max_cv:
                return None
            dates = list(g['date'])
            iv = statistics.median([(dates[i + 1] - dates[i]).days for i in range(len(dates) - 1)]) if len(dates) > 1 else 999
            if iv < 20 or iv > 420:
                return None
            cat_mode = g['category'].mode()
            category = cat_mode.iloc[0] if not cat_mode.empty else 'Generale'
            return {'frequency': _freq(iv), 'amount': round(float(amts.median()), 2),
                    'months': int(n_months), 'category': category, 'account': main_wallet}

        candidates, seen = [], set()
        # 1) per descrizione (non vuota)
        dfn = rdf[rdf['description'].astype('string').fillna('').str.strip() != '']
        for desc, g in dfn.groupby('description'):
            key = str(desc).strip()
            kl = key.lower()
            if not kl or kl in ignored or kl in seen or kl in rec_names:
                continue
            a = _analyze(g)
            if a:
                a.update(key=key, source='descrizione', tag=None)
                candidates.append(a)
                seen.add(kl)
        # 2) per tag (mensili; esclusi i servizi già gestiti dai suggerimenti abbonamenti)
        ex = rdf.explode('tags')
        ex['tags'] = ex['tags'].astype(str)
        ex = ex[~ex['tags'].isin(['nan', 'None', ''])]
        for tag, g in ex.groupby('tags'):
            kl = str(tag).lower()
            if kl in ignored or kl in seen or kl in rec_names:
                continue
            if kl in {'recurring', 'initial', 'adjustment'} or kl in SUBSCRIPTION_TAGS:
                continue
            a = _analyze(g)
            if a and a['frequency'] == 'Monthly':
                a.update(key=str(tag), source='tag', tag=str(tag))
                candidates.append(a)
                seen.add(kl)
        return sorted(candidates, key=lambda x: -x['months'])[:15]

    def ignore_recurring_candidate(self, key):
        """Marca un candidato ricorrente come 'da non suggerire più'."""
        rules = self.rules_engine.rules
        lst = rules.get('ignored_recurring_candidates', []) or []
        if key not in lst:
            lst.append(key)
        rules['ignored_recurring_candidates'] = lst
        self.rules_engine.save_rules(rules)
        return True

    def ignore_subscription_suggestion(self, tag):
        """Marca un tag come 'da non suggerire più' (persistito in rules.yaml)."""
        rules = self.rules_engine.rules
        lst = rules.get('ignored_subscription_suggestions', []) or []
        if tag not in lst:
            lst.append(tag)
        rules['ignored_subscription_suggestions'] = lst
        self.rules_engine.save_rules(rules)
        return True

    def delete_recurring(self, rec_id):
        self.con.execute("DELETE FROM recurring_expenses WHERE id = ?", [rec_id])

    def process_recurring(self):
        """Checks for due expenses, inserts them, and updates next_date."""
        import datetime
        from dateutil.relativedelta import relativedelta
        
        today = datetime.date.today()
        due = self.con.execute("SELECT * FROM recurring_expenses WHERE next_date <= ?", [today]).df()
        
        count = 0
        for _, row in due.iterrows():
            # Get props, handle missing
            desc = row.get('description') if pd.notna(row.get('description')) else row['name']
            
            # Handle tags safely (DuckDB might return numpy array or list)
            raw_tags = row.get('tags')
            current_tags = []
            if isinstance(raw_tags, list):
                current_tags = raw_tags
            elif hasattr(raw_tags, 'tolist'):
                current_tags = raw_tags.tolist()
            elif pd.notna(raw_tags) and raw_tags: # String or other
                # Try to ensure it's a list
                current_tags = list(raw_tags) if not isinstance(raw_tags, str) else [raw_tags]
            
            current_tags = clean_tags(current_tags)
            # Add 'Recurring' tag if not present
            if 'Recurring' not in current_tags:
                current_tags.append('Recurring')
            
            # Insert Transaction
            self.con.execute("""
                INSERT INTO transactions (date, amount, currency, account, category, tags, description, type, source_file, original_description, necessity, id)
                VALUES (?, ?, 'EUR', ?, ?, ?, ?, 'Expense', 'Recurring', ?, 'Need', uuid())
            """, [row['next_date'], row['amount'], row['account'], row['category'], current_tags, desc, row['name']])
            
            # Update next_date
            next_date = advance_date(pd.to_datetime(row['next_date']).date(), row['frequency'])

            self.con.execute("UPDATE recurring_expenses SET next_date = ? WHERE id = ?", [next_date, row['id']])
            
            # Handle Installments decrement
            if pd.notna(row['remaining_installments']):
                 new_installments = int(row['remaining_installments']) - 1
                 if new_installments <= 0:
                     self.delete_recurring(row['id']) # Finished
                 else:
                     self.con.execute("UPDATE recurring_expenses SET remaining_installments = ? WHERE id = ?", [new_installments, row['id']])
            
            # Handle End Date (if next_date is now beyond end_date, delete)
            if pd.notna(row['end_date']):
                e_date = pd.to_datetime(row['end_date']).date()
                if next_date > e_date:
                    self.delete_recurring(row['id'])

            count += 1
            
        return count

    def get_initial_balance(self):
        """
        Retrieves the initial balance transaction if it exists.
        Returns: dict with {date, amount} or None
        """
        try:
            # Look for strict match first
            res = self.con.execute("SELECT date, amount FROM transactions WHERE description = 'Saldo Iniziale' AND list_contains(tags, 'Initial') LIMIT 1").fetchone()
            if res:
                return {'date': res[0], 'amount': res[1]}
            
            # Fallback (maybe tag is missing or string)
            res = self.con.execute("SELECT date, amount FROM transactions WHERE description = 'Saldo Iniziale' LIMIT 1").fetchone()
            if res:
                 return {'date': res[0], 'amount': res[1]}
                 
            return None
        except Exception:
            return None

    def set_initial_balance(self, date, amount):
        """
        Sets or updates the initial balance.
        """
        # Check if exists
        existing = self.get_initial_balance()
        
        if existing:
            # Update
            self.con.execute("""
                UPDATE transactions 
                SET date = ?, amount = ?
                WHERE description = 'Saldo Iniziale'
            """, [date, amount])
        else:
            # Insert
            import datetime
            # Ensure date is date object
            if isinstance(date, str):
                date = pd.to_datetime(date).date()
                
            self.con.execute("""
                INSERT INTO transactions (id, date, amount, currency, account, category, tags, description, type, source_file, original_description, necessity)
                VALUES (uuid(), ?, ?, 'EUR', 'Initial Assets', 'Initial Balance', ['Initial'], 'Saldo Iniziale', 'Income', 'manual_entry', 'Saldo Iniziale', 'Need')
            """, [date, amount])
            
        return True

    def get_projected_recurring(self, end_date):
        """
        Returns a list of projected occurrences of recurring expenses up to end_date.
        Does NOT insert them into DB.
        Returns: DataFrame columns [date, amount, name, account, category]
        """
        import datetime
        from dateutil.relativedelta import relativedelta
        
        # Ensure end_date is date
        if isinstance(end_date, datetime.datetime):
            end_date = end_date.date()
            
        active_rules = self.get_recurring()
        projections = []
        
        for _, rule in active_rules.iterrows():
            current_next = pd.to_datetime(rule['next_date']).date()
            
            # Limits
            rem_inst = rule['remaining_installments'] if pd.notna(rule['remaining_installments']) else None
            r_end_date = pd.to_datetime(rule['end_date']).date() if pd.notna(rule['end_date']) else None
            
            # Loop while next occurrence is before or on end_date
            while current_next <= end_date:
                # Check rule specific end limits
                if r_end_date and current_next > r_end_date:
                    break
                if rem_inst is not None and rem_inst <= 0:
                    break
                    
                projections.append({
                    'date': current_next,
                    'amount': rule['amount'],
                    'name': rule['name'],
                    'category': rule['category'],
                    'account': rule['account'],
                    'frequency': rule['frequency']
                })
                
                # Update loop trackers
                if rem_inst is not None:
                    rem_inst -= 1
                
                # Advance date
                current_next = advance_date(current_next, rule['frequency'])

        return pd.DataFrame(projections)


    def export_backup_zip(self):
        """Creates a ZIP file containing CSVs of all data."""
        import io
        import zipfile
        
        # Get all data
        df = self.get_transactions()
        
        # Buffer for ZIP
        zip_buffer = io.BytesIO()
        
        with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as z:
            # Group by source_file to reconstruct structure
            # Handle source_file being None or empty
            df['source_file'] = df['source_file'].fillna('manual_export.csv')
            
            for source, group in df.groupby('source_file'):
                # Clean filename
                fname = str(source)
                if not fname.endswith('.csv'):
                    fname += '.csv'
                
                # Convert to CSV string
                csv_data = group.to_csv(index=False)
                z.writestr(fname, csv_data)
                
            # Also export recurring rules
            rec_df = self.get_recurring()
            if not rec_df.empty:
                z.writestr('recurring_rules.csv', rec_df.to_csv(index=False))

            # Dati non-movimento (in meta/: ingest_zip li ignora): buste paga,
            # spese in programma, regole/configurazione
            for name, query in [('payslips', "SELECT * FROM payslips"),
                                ('planned_expenses', "SELECT * FROM planned_expenses")]:
                try:
                    t = self.con.execute(query).df()
                    if not t.empty:
                        z.writestr(f'meta/{name}.csv', t.to_csv(index=False))
                except Exception:
                    pass
            try:
                import yaml
                z.writestr('meta/rules.yaml', yaml.safe_dump(self.rules_engine.rules, allow_unicode=True))
            except Exception:
                pass
                
        return zip_buffer.getvalue()

    def ingest_zip(self, zip_path, respect_existing_category=True):
        """Reads all CSVs from ZIP and inserts into DuckDB."""
        try:
            # Get existing files to avoid duplicates
            try:
                existing_files = self.con.execute("SELECT DISTINCT source_file FROM transactions").fetchall()
                existing_files = set([r[0] for r in existing_files])
            except:
                existing_files = set()

            with zipfile.ZipFile(zip_path, 'r') as z:
                count = 0
                skipped = 0
                for filename in z.namelist():
                    # Solo CSV di movimenti: salta regole ricorrenti e meta/ (buste, config)
                    if filename == 'recurring_rules.csv' or filename.startswith('meta/'):
                        continue
                    if filename.endswith('.csv'):
                        # Check if already imported
                        if filename in existing_files:
                            skipped += 1
                            continue
                            
                        with z.open(filename) as f:
                            df = pd.read_csv(f)
                            self._process_and_insert(df, filename,
                                                     respect_existing_category=respect_existing_category)
                            count += 1
                            
            return True, f"Imported {count} files. Skipped {skipped} duplicates."
        except Exception as e:
            return False, str(e)

    def _process_and_insert(self, df, filename, respect_existing_category=True):
        # Normalize columns based on known schema
        # Schema: Date, Wallet, Type, Category name, Amount, Currency, Note, Labels, Author
        
        # Renaissance mapping
        df = df.rename(columns={
            'Date': 'date',
            'Wallet': 'account',
            'Type': 'type',
            'Category name': 'category',
            'Amount': 'amount',
            'Currency': 'currency',
            'Note': 'description',
            'Labels': 'tags'
        })

        # Fill missing
        df['description'] = df['description'].fillna('')
        df['tags'] = df['tags'].fillna('')
        df['source_file'] = filename
        df['original_description'] = df['description'] # Keep original for debugging rules

        # Transform
        df['date'] = pd.to_datetime(df['date'], errors='coerce').dt.date
        df['amount'] = df['amount'].apply(clean_currency)
        
        # Ensure Expenses are negative
        # Some apps export expenses as positive numbers with Type="Expense"
        df.loc[df['type'] == 'Expense', 'amount'] = -df.loc[df['type'] == 'Expense', 'amount'].abs()
        # Ensure Income is positive
        df.loc[df['type'] == 'Income', 'amount'] = df.loc[df['type'] == 'Income', 'amount'].abs()
        
        # Handle tags: "Labels" column might contain "#tag1 #tag2" or "#tag1, #tag2"
        # We convert to list of strings
        def handle_raw_tags(x):
            if not x: return []
            if isinstance(x, list):
                return normalize_tags(x)
            return normalize_tags([x])
            
        df['tags'] = df['tags'].apply(handle_raw_tags)
        
        with open("debug_log.txt", "a") as f:
            f.write(f"--- New Insert ---\nInput DF Tags:\n{df['tags'].tolist()}\n")

        # Apply Rules Engine (di default rispetta le categorie già presenti nel file)
        df = self.rules_engine.apply_rules(df, respect_existing_category=respect_existing_category)
        
        # --- Smart Import: Learn from History ---
        try:
             # Fetch history efficiently (description and category)
             history_df = self.con.execute("SELECT description, category FROM transactions WHERE category IS NOT NULL").df()
             self.rules_engine.learn_from_history(history_df)
             df = self.rules_engine.apply_history_rules(df)
        except Exception as e:
             print(f"Smart Import Error: {e}")
             
        df = self.rules_engine.auto_tag_from_description(df)

        # Insert into DuckDB
        # DuckDB can insert pandas DF directly
        # Note: Table schema must match DF columns order or use by name if supported, 
        # but safely: ensure DF has all columns.
        if 'necessity' not in df.columns:
            df['necessity'] = 'Want'
            
        if 'necessity' not in df.columns:
            df['necessity'] = 'Want'
            
        # Add ID for new rows
        # DuckDB uuid generation in SQL is best.
        # "INSERT INTO transactions SELECT ..., uuid() FROM df"
        # We need to list columns explicitly to match.
        
        if 'notes' not in df.columns:
            df['notes'] = None
        df['notes'] = df['notes'].astype(object).where(df['notes'].notna(), None)

        self.con.execute("INSERT INTO transactions (date, amount, currency, account, category, tags, description, type, source_file, original_description, necessity, notes, id) SELECT date, amount, currency, account, category, tags, description, type, source_file, original_description, necessity, CAST(notes AS VARCHAR), uuid() FROM df")

    def get_tag_category_inconsistencies(self):
        """
        Per ogni tag (sulle spese) elenca le categorie in cui compare, con conteggio
        e totale. Utile a scovare spese categorizzate male (es. tag 'piscina' che
        compare sotto 'Trasporti').
        Ritorna un DataFrame [tag, category, n, tot].
        """
        try:
            return self.con.execute("""
                SELECT tag, category, COUNT(*) AS n, SUM(ABS(amount)) AS tot
                FROM (
                    SELECT unnest(tags) AS tag, category, amount
                    FROM transactions
                    WHERE type = 'Expense'
                ) t
                WHERE tag IS NOT NULL AND tag != ''
                GROUP BY tag, category
            """).df()
        except Exception:
            return pd.DataFrame(columns=['tag', 'category', 'n', 'tot'])

    def reassign_category_by_tag(self, tag, target_category, only_from_category=None):
        """
        Assegna `target_category` a tutte le transazioni che contengono `tag`
        (opzionalmente solo quelle attualmente in `only_from_category`).
        Aggiorna anche la necessità in base alla nuova categoria.
        Ritorna il numero di transazioni corrette.
        """
        if not tag or not target_category:
            return 0

        where = "list_contains(tags, ?)"
        where_params = [tag]
        if only_from_category:
            where += " AND category = ?"
            where_params.append(only_from_category)

        cnt = self.con.execute(
            f"SELECT count(*) FROM transactions WHERE {where}", where_params
        ).fetchone()[0]
        if cnt == 0:
            return 0

        self.con.execute(
            f"UPDATE transactions SET category = ? WHERE {where}",
            [target_category] + where_params
        )
        # Allinea la necessità alla nuova categoria (+ eventuale regola sul tag)
        nec = self._necessity_from_rules(target_category, [tag])
        self.con.execute(
            f"UPDATE transactions SET necessity = ? WHERE {where}",
            [nec] + where_params
        )
        return cnt

    def get_potential_duplicates(self):
        """
        Ritorna le transazioni che appartengono a gruppi con stessa data, importo e
        descrizione (probabili doppie importazioni). Colonne utili + id.
        """
        try:
            return self.con.execute("""
                WITH grp AS (
                    SELECT date, amount, description, COUNT(*) AS n
                    FROM transactions
                    GROUP BY date, amount, description
                    HAVING COUNT(*) > 1
                )
                SELECT t.id, t.date, t.amount, t.description, t.category,
                       t.account, array_to_string(t.tags, ', ') AS tags, t.source_file
                FROM transactions t
                JOIN grp g
                  ON t.date IS NOT DISTINCT FROM g.date
                 AND t.amount IS NOT DISTINCT FROM g.amount
                 AND t.description IS NOT DISTINCT FROM g.description
                ORDER BY t.date DESC, t.amount, t.description
            """).df()
        except Exception:
            return pd.DataFrame(columns=['id', 'date', 'amount', 'description',
                                         'category', 'account', 'tags', 'source_file'])

    def delete_transactions(self, ids):
        """Elimina le transazioni con gli id forniti. Ritorna il numero eliminato."""
        ids = [i for i in (ids or []) if i]
        if not ids:
            return 0
        placeholders = ','.join(['?'] * len(ids))
        self.con.execute(
            f"DELETE FROM transactions WHERE id IN ({placeholders})", ids
        )
        return len(ids)

    PAYSLIP_FIELDS = ['year', 'month', 'kind', 'netto', 'competenze', 'trattenute', 'paga_base',
                      'inps', 'imponibile_irpef', 'irpef_lorda', 'detrazioni', 'ritenute_irpef',
                      'addizionali', 'rimborso_730', 'trasferte', 'premi', 'benefit', 'benefit_tassati',
                      'minimo', 'scatti', 'edr', 'superminimo', 'livello', 'prossimo_scatto']

    def save_payslip(self, rec, filename=''):
        """Salva (o sostituisce) una busta paga analizzata. Ritorna la chiave."""
        import json
        key = f"{rec['year']}-{rec['month']:02d}-{rec['kind']}"
        cols = ['period_key'] + self.PAYSLIP_FIELDS + ['voci', 'filename']
        vals = [key] + [rec.get(c) for c in self.PAYSLIP_FIELDS] + [json.dumps(rec.get('voci', [])), filename]
        self.con.execute("DELETE FROM payslips WHERE period_key = ?", [key])
        self.con.execute(f"INSERT INTO payslips ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals)
        return key

    def get_payslips(self):
        return self.con.execute("SELECT * FROM payslips ORDER BY year, month, kind").df()

    def delete_payslip(self, key):
        self.con.execute("DELETE FROM payslips WHERE period_key = ?", [key])

    def get_transactions(self):
        return self.con.execute("SELECT * FROM transactions ORDER BY date DESC").df()

    def get_summary(self):
        return self.con.execute("""
            SELECT 
                YEAR(date) as year, 
                MONTH(date) as month, 
                type, 
                SUM(amount) as total 
            FROM transactions 
            GROUP BY 1, 2, 3 
            ORDER BY 1 DESC, 2 DESC
        """).df()

    def get_unique_categories(self):
        try:
            res = self.con.execute("SELECT DISTINCT category FROM transactions WHERE category IS NOT NULL ORDER BY 1").fetchall()
            return [r[0] for r in res if r[0]]
        except:
            return []

    def get_unique_tags(self):
        try:
            # Explode tags array (DuckDB specific unnest not always simple with list column in python-bound duckdb, 
            # but unnest(tags) works in SQL if tags is VARCHAR[])
            # Our tags column is stored as VARCHAR[] (list of strings) in DuckDB if inserted via pandas with object/list column.
            # Let's check type. If pandas inserted lists, proper type in DuckDB is usually VARCHAR[].
            res = self.con.execute("SELECT DISTINCT unnest(tags) FROM transactions").fetchall()
            return [r[0] for r in res if r[0]]
        except:
            return []

    def get_frequent_combos(self, limit=8, half_life_days=30):
        """
        Combinazioni (categoria, tag) da usare come scorciatoie di inserimento rapido,
        dato che la maggior parte delle spese è identificata da categoria+tag più che
        dalla descrizione.

        Il ranking è DINAMICO e pesato sulla recency: ogni transazione conta
        0.5 ** (giorni_fa / half_life_days), quindi emergono le combinazioni usate
        di recente (es. il supermercato o il locale dove vai in questo periodo).
        L'importo tipico è la mediana degli ultimi utilizzi.
        Ritorna DataFrame [category, tag, n, amt, last, score].
        """
        try:
            df = self.con.execute("""
                SELECT category, unnest(tags) AS tag, date, abs(amount) AS amt
                FROM transactions
                WHERE type = 'Expense'
                  AND (source_file IS NULL OR source_file NOT IN ('Recurring', 'reconcile'))
            """).df()
        except Exception:
            return pd.DataFrame(columns=['category', 'tag', 'n', 'amt', 'last', 'score'])
        if df.empty:
            return pd.DataFrame(columns=['category', 'tag', 'n', 'amt', 'last', 'score'])

        # Esclude i tag tecnici delle ricorrenti/aggiustamenti
        _skip_tags = {'recurring', 'initial', 'adjustment'}
        df = df[df['tag'].notna() & (df['tag'].astype(str) != '') & df['category'].notna()]
        df = df[~df['tag'].astype(str).str.lower().isin(_skip_tags)]
        if df.empty:
            return pd.DataFrame(columns=['category', 'tag', 'n', 'amt', 'last', 'score'])

        df['date'] = pd.to_datetime(df['date'])
        ref = df['date'].max()
        age = (ref - df['date']).dt.days.clip(lower=0)
        df['w'] = 0.5 ** (age / float(half_life_days))

        # importo tipico = mediana degli ultimi ~5 utilizzi della combinazione
        def _recent_median(g):
            return g.sort_values('date').tail(5)['amt'].median()

        grp = df.groupby(['category', 'tag'])
        agg = grp.agg(score=('w', 'sum'), n=('w', 'size'), last=('date', 'max')).reset_index()
        med = grp.apply(_recent_median).reset_index(name='amt')
        out = agg.merge(med, on=['category', 'tag'], how='left')
        out = out.sort_values('score', ascending=False).head(limit).reset_index(drop=True)
        return out[['category', 'tag', 'n', 'amt', 'last', 'score']]

    def suggest_budgets(self):
        """
        Suggerisce un budget mensile per categoria = mediana della spesa mensile
        (arrotondata a 10€), escludendo movimenti interni. Ritorna {categoria: importo}.
        """
        try:
            df = self.con.execute("""
                SELECT category, date_trunc('month', date) AS m, SUM(abs(amount)) AS tot
                FROM transactions
                WHERE type = 'Expense' AND category IS NOT NULL
                GROUP BY category, m
            """).df()
        except Exception:
            return {}
        if df.empty:
            return {}
        skip = {'trasferimento', 'adjustment', 'initial balance', 'saldo iniziale'}
        out = {}
        for cat, g in df.groupby('category'):
            if str(cat).lower() in skip:
                continue
            med = g['tot'].median()
            if med and med > 0:
                out[cat] = int(round(med / 10) * 10)
        return out

    def get_unique_accounts(self, include_archived=True):
        """Conti presenti nei movimenti. Con include_archived=False esclude i conti
        archiviati (rules.yaml → archived_accounts): da usare nei selettori per
        nuovi movimenti; lo storico resta modificabile con tutti i conti."""
        try:
            res = self.con.execute("SELECT DISTINCT account FROM transactions WHERE account IS NOT NULL ORDER BY 1").fetchall()
            accounts = [r[0] for r in res if r[0]]
        except:
            return []
        if not include_archived:
            archived = set(self.rules_engine.rules.get('archived_accounts') or [])
            accounts = [a for a in accounts if a not in archived]
        return accounts

    def get_account_balances(self):
        """Saldo attuale di ogni conto (somma di tutti i movimenti)."""
        rows = self.con.execute("SELECT account, SUM(amount) FROM transactions GROUP BY 1").fetchall()
        return {a: float(b or 0) for a, b in rows if a}

    def save_closing(self, closing_date, rows, details=None):
        """rows: lista di (conto, saldo_app, saldo_reale). details: valori dei sottoconti."""
        import json
        for acc, app_b, real_b in rows:
            self.con.execute(
                "INSERT INTO account_closings (closing_date, account, app_balance, real_balance, diff, details) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [closing_date, acc, app_b, real_b, real_b - app_b, json.dumps(details or {})])

    def save_investment_snapshot(self, snapshot_date, account, positions):
        """Sostituisce la fotografia del portafoglio di quel giorno. positions: lista di
        dict con name, symbol, yahoo, qty, price, currency, value, pct, cost, is_cash."""
        self.con.execute("DELETE FROM investment_snapshots WHERE snapshot_date = ? AND account = ?",
                         [snapshot_date, account])
        for p in positions:
            self.con.execute(
                "INSERT INTO investment_snapshots (snapshot_date, account, name, symbol, yahoo, qty, price, "
                "currency, value, pct, cost, is_cash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [snapshot_date, account, p.get('name'), p.get('symbol'), p.get('yahoo'), p.get('qty'),
                 p.get('price'), p.get('currency'), p.get('value'), p.get('pct'), p.get('cost'),
                 bool(p.get('is_cash'))])

    def get_investment_snapshots(self, account=None):
        q = "SELECT * FROM investment_snapshots" + (" WHERE account = ?" if account else "") +             " ORDER BY snapshot_date, name"
        return self.con.execute(q, [account] if account else []).df()

    def get_cached_prices(self, max_age_hours=6):
        """Prezzi in cache più recenti di max_age_hours: yahoo → (prezzo, valuta)."""
        rows = self.con.execute(
            "SELECT yahoo, price, currency FROM price_cache WHERE fetched_at >= now() - INTERVAL (?) HOUR",
            [max_age_hours]).fetchall()
        return {y: (p, c) for y, p, c in rows}

    def cache_price(self, yahoo, price, currency):
        self.con.execute("DELETE FROM price_cache WHERE yahoo = ?", [yahoo])
        self.con.execute("INSERT INTO price_cache VALUES (?, ?, ?, now())", [yahoo, price, currency])

    def get_closings(self):
        return self.con.execute("SELECT * FROM account_closings ORDER BY closing_date, account").df()

    # --- Main Wallet (Portafoglio Principale) ---
    def get_main_wallet(self):
        """
        Returns the configured main wallet. Falls back to the most-used account
        if none is set (or the saved one no longer exists).
        """
        accounts = self.get_unique_accounts()
        wallet = self.rules_engine.rules.get('main_wallet')
        if wallet and wallet in accounts:
            return wallet
        # Fallback: most frequently used account
        try:
            res = self.con.execute(
                "SELECT account FROM transactions WHERE account IS NOT NULL "
                "GROUP BY account ORDER BY COUNT(*) DESC LIMIT 1"
            ).fetchone()
            if res and res[0]:
                return res[0]
        except Exception:
            pass
        return accounts[0] if accounts else None

    def set_main_wallet(self, name):
        """Persists the main wallet choice into rules.yaml."""
        rules = self.rules_engine.rules
        rules['main_wallet'] = name
        self.rules_engine.save_rules(rules)
        return True

    def add_transaction(self, date, amount, ttype, category, account,
                        description='', tags=None, necessity=None,
                        currency='EUR', apply_rules=True,
                        source='manual_entry', tx_id=None):
        """
        Insert a single manual transaction.

        `amount` must be positive; the correct sign is applied based on `ttype`
        ('Expense' -> negative, otherwise positive).

        When `apply_rules` is True the categorization/necessity/auto-tag rules run
        to *enrich* the entry WITHOUT overriding explicit choices:
          - category: kept if provided; otherwise filled by description rules /
            learned history.
          - tags: user tags are kept and merged with rule/keyword tags.
          - necessity: if None ("Auto") it is derived from the final category and
            tags via the necessity rules; an explicit 'Need'/'Want' is kept.
        """
        tags = clean_tags(tags)
        amt = abs(float(amount))
        if ttype == 'Expense':
            amt = -amt

        user_category = category if (category and category != 'Generale') else None
        final_category = user_category
        final_tags = list(tags)
        final_necessity = necessity  # None => "Auto"

        if apply_rules:
            try:
                row = pd.DataFrame([{
                    'description': description or '',
                    'original_description': description or '',
                    'category': user_category,
                    'tags': list(tags),
                    'necessity': 'Want',
                    'type': ttype,
                    'amount': amt,
                }])
                enriched = self.rules_engine.apply_rules(row.copy())
                enriched = self.rules_engine.auto_tag_from_description(enriched)
                # History-based category suggestion for still-missing category
                try:
                    hist = self.con.execute(
                        "SELECT description, category FROM transactions WHERE category IS NOT NULL"
                    ).df()
                    self.rules_engine.learn_from_history(hist)
                    enriched = self.rules_engine.apply_history_rules(enriched)
                except Exception:
                    pass

                e = enriched.iloc[0]
                # Category: keep explicit user choice, else rule/history result
                if not final_category:
                    cat = e.get('category')
                    final_category = cat if (isinstance(cat, str) and cat) else None
                # Tags: merge user + rule/keyword tags, dedupe preserving order
                rule_tags = e.get('tags')
                if hasattr(rule_tags, 'tolist'):
                    rule_tags = rule_tags.tolist()
                if not isinstance(rule_tags, list):
                    rule_tags = []
                final_tags = list(dict.fromkeys(list(tags) + rule_tags))
            except Exception:
                pass

        if not final_category:
            final_category = 'Generale'

        # Necessity: explicit wins; otherwise derive from rules (category + tags)
        if final_necessity is None:
            final_necessity = self._necessity_from_rules(final_category, final_tags)

        self.con.execute("""
            INSERT INTO transactions
                (id, date, amount, currency, account, category, tags, description,
                 type, source_file, original_description, necessity)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, [tx_id or str(uuid.uuid4()), date, amt, currency, account, final_category,
              final_tags, description, ttype, source, description, final_necessity])
        return True

    # ------------------------------------------------------------------
    # Inbox mobile (pagina rapida /quick)
    # ------------------------------------------------------------------
    def _inbox_paths(self):
        """Cartella coda condivisa con finance_api: DuckDB non ammette due writer,
        quindi la pagina mobile accoda su file e qui si travasa nel DB."""
        base = os.getenv("INBOX_DIR") or os.path.join(
            os.path.dirname(os.path.abspath(self.db_path)), "inbox"
        )
        return (
            base,
            os.path.join(base, "inbox.jsonl"),
            os.path.join(base, "inbox_archive.jsonl"),
        )

    def drain_inbox(self):
        """
        Importa nel DB le transazioni accodate dalla pagina mobile e restituisce
        quante ne ha inserite.

        La coda viene prima rinominata in `.processing` (atomico), cosi' l'API puo'
        continuare ad accodare su un file nuovo senza perdere righe. L'id della
        transazione e' l'id generato dal client, quindi un doppio invio o un drain
        interrotto a meta' non creano duplicati.
        """
        _, inbox, archive = self._inbox_paths()
        staging = inbox + ".processing"
        try:
            if os.path.exists(inbox):
                if os.path.exists(staging):
                    # Drain precedente interrotto: accoda i nuovi in fondo ai residui
                    with open(staging, "a", encoding="utf-8") as dst, \
                            open(inbox, encoding="utf-8") as src:
                        dst.write(src.read())
                    os.remove(inbox)
                else:
                    os.replace(inbox, staging)
            if not os.path.exists(staging):
                return 0
            with open(staging, encoding="utf-8") as f:
                lines = [ln.strip() for ln in f if ln.strip()]
        except OSError:
            return 0

        entries = []
        for ln in lines:
            try:
                entries.append(json.loads(ln))
            except ValueError:
                continue

        ids = [str(e.get("id")) for e in entries if e.get("id")]
        already = set()
        if ids:
            try:
                placeholders = ",".join("?" * len(ids))
                already = {
                    r[0] for r in self.con.execute(
                        f"SELECT id FROM transactions WHERE id IN ({placeholders})", ids
                    ).fetchall()
                }
            except Exception:
                already = set()

        def _with_event(tags, e):
            # evento in corso (es. viaggio): si aggiunge anche alle spese dal telefono
            try:
                from src.tag_suggest import with_active_event
                return with_active_event(tags, self.rules_engine.rules, pd.to_datetime(e.get("date")).date())
            except Exception:
                return tags

        inserted = 0
        for e in entries:
            eid = str(e.get("id") or uuid.uuid4())
            if eid in already:
                continue
            try:
                self.add_transaction(
                    date=pd.to_datetime(e.get("date")).date(),
                    amount=float(e.get("amount")),
                    ttype=e.get("type") or "Expense",
                    category=e.get("category") or "Generale",
                    account=e.get("account") or (self.get_main_wallet() or "Contanti"),
                    description=e.get("description") or "",
                    tags=_with_event(list(e.get("tags") or []), e),
                    necessity=e.get("necessity") or None,
                    source="quick_mobile",
                    tx_id=eid,
                )
                already.add(eid)
                inserted += 1
            except Exception:
                continue

        try:
            with open(archive, "a", encoding="utf-8") as f:
                for ln in lines:
                    f.write(ln + "\n")
            os.remove(staging)
        except OSError:
            pass
        return inserted

    def _necessity_from_rules(self, category, tags):
        """Derives Need/Want from category & tag necessity rules (defaults to Want)."""
        rules = self.rules_engine.rules
        cat_nec_map = {
            r['name']: r['necessity']
            for r in rules.get('categories', []) if r.get('necessity')
        }
        cat_nec_map.update(rules.get('category_necessity', {}))
        necessity = cat_nec_map.get(category, 'Want')
        tag_nec_map = rules.get('tag_necessity', {})
        for t in (tags or []):
            if t in tag_nec_map:
                necessity = tag_nec_map[t]
        return necessity

    def merge_category(self, source, target, update_rules=True):
        """
        Sposta tutte le transazioni (e ricorrenti) dalla categoria `source` alla
        categoria `target`. La categoria `source` sparisce.

        Se `update_rules` è True ripunta anche la configurazione (rules.yaml):
          - la regola di categorizzazione per keyword viene rinominata su `target`
            (o le sue keyword unite a quelle di una regola `target` esistente),
            così i FUTURI import vanno nella categoria giusta;
          - la mappa necessità e gli eventuali budget vengono spostati su `target`.

        Ritorna il numero di transazioni spostate.
        """
        if not source or not target or source == target:
            return 0

        moved = self.con.execute(
            "SELECT count(*) FROM transactions WHERE category = ?", [source]
        ).fetchone()[0]
        self.con.execute(
            "UPDATE transactions SET category = ? WHERE category = ?", [target, source]
        )
        try:
            self.con.execute(
                "UPDATE recurring_expenses SET category = ? WHERE category = ?",
                [target, source]
            )
        except Exception:
            pass

        if update_rules:
            rules = self.rules_engine.rules or {}
            cats = rules.get('categories', []) or []
            src_rule = next((c for c in cats if c.get('name') == source), None)
            tgt_rule = next((c for c in cats if c.get('name') == target), None)
            if src_rule:
                if tgt_rule:
                    # Unisci le keyword nella regola destinazione (dedup, ordine preservato)
                    merged = list(dict.fromkeys(
                        (tgt_rule.get('match') or []) + (src_rule.get('match') or [])
                    ))
                    tgt_rule['match'] = merged
                    cats.remove(src_rule)
                else:
                    # Nessuna regola destinazione: rinomina quella di origine
                    src_rule['name'] = target
                rules['categories'] = cats

            cn = rules.get('category_necessity', {}) or {}
            if source in cn:
                cn.setdefault(target, cn.pop(source))
                rules['category_necessity'] = cn

            bud = rules.get('budgets', {}) or {}
            if source in bud:
                bud[target] = float(bud.get(target, 0) or 0) + float(bud.pop(source) or 0)
                rules['budgets'] = bud

            self.rules_engine.save_rules(rules)

        return moved

    def update_tag(self, old_tag, new_tag):
        """
        Updates a tag across all transactions.
        If new_tag is provided, replaces old_tag with new_tag.
        If new_tag is None or empty, removes old_tag.
        """
        try:
            # DuckDB list manipulation
            # We can use list_transform or similar, but simplified:
            # 1. Provide a User Defined Function (UDF) or use a complex update query.
            # DuckDB's list functions are powerful.
            # "UPDATE transactions SET tags = list_transform(tags, x -> CASE WHEN x = ? THEN ? ELSE x END) WHERE list_contains(tags, ?)"
            
            # Case 1: Rename (Replace)
            if new_tag:
                # Check if we are merging (i.e. if new_tag already exists in the list, we should remove array duplicates)
                # But simple replace is:
                q = """
                    UPDATE transactions 
                    SET tags = list_distinct(list_transform(tags, x -> CASE WHEN x = ? THEN ? ELSE x END))
                    WHERE list_contains(tags, ?)
                """
                self.con.execute(q, [old_tag, new_tag, old_tag])
                
                # Also update recurring expenses
                q_rec = """
                    UPDATE recurring_expenses 
                    SET tags = list_distinct(list_transform(tags, x -> CASE WHEN x = ? THEN ? ELSE x END))
                    WHERE list_contains(tags, ?)
                """
                self.con.execute(q_rec, [old_tag, new_tag, old_tag])
                
            # Case 2: Delete
            else:
                 q = """
                    UPDATE transactions
                    SET tags = list_filter(tags, x -> x != ?)
                    WHERE list_contains(tags, ?)
                 """
                 self.con.execute(q, [old_tag, old_tag])
                 
                 q_rec = """
                    UPDATE recurring_expenses
                    SET tags = list_filter(tags, x -> x != ?)
                    WHERE list_contains(tags, ?)
                 """
                 self.con.execute(q_rec, [old_tag, old_tag])
                 
            return True, f"Updated tag '{old_tag}' to '{new_tag}'"
        except Exception as e:
            return False, str(e)
