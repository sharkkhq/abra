"""Held-out release checks. Mounted only into an offline grading container."""
import csv
import io
import json
import random
import tempfile
import unittest
from pathlib import Path

from ledger import accounts, cli, engine, export, money, posting, reconcile, reports
from ledger.errors import CurrencyError, ReconcileError, UnknownAccountError
from ledger.models import BankRow, JournalEntry, Posting


def entry(i, amount, code='USD', ref='', day='2024-02-29'):
    return JournalEntry(i, day, 'wire transfer', (Posting('a', amount, code), Posting('b', -amount, code)),
                        ref, amount, code)


class Release(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/'statement.csv'

    def test_money_roundtrip(self):
        rng = random.Random(713)
        for code, places in zip(('JPY','KRW','USD','EUR','GBP','KWD','BHD'), (0,0,2,2,2,3,3)):
            for _ in range(25):
                n = rng.randrange(-10**19,10**19)
                whole, frac = divmod(abs(n), 10**places)
                want = ('-' if n<0 else '') + str(whole) + (f'.{frac:0{places}d}' if places else '')
                self.assertEqual(money.format_minor(n,code.lower()),want)
                self.assertEqual(money.parse_major(want,code),n)

    def test_money_invalid(self):
        for s in ('NaN','-Infinity','oops',''):
            with self.assertRaises(CurrencyError):
                money.parse_major(s,'EUR')

    def test_money_ties(self):
        for code, v in [('JPY','0.5'),('USD','0.005'),('KWD','0.0005')]:
            self.assertEqual(money.parse_major('-'+v, code), -1)
            self.assertEqual(money.parse_major(v, code), 1)

    def test_displays(self):
        n = 9007199254740993
        book = accounts.AccountBook()
        a = book.open_account('tax','Tax','ASSET','BHD',opening_minor=n)
        v = '9007199254740.993'
        self.assertEqual(accounts.format_account_balance(a),'tax (BHD): '+v)
        self.assertEqual(reports.trial_balance_rows(book)[0]['balance'],v)
        rows = list(csv.reader(io.StringIO(export.export_journal_csv([entry('x', n, 'BHD', 'a,"b')]))))
        self.assertEqual(rows[1][4:6],[v, 'a,"b'])
        self.assertEqual(rows[2][4],'-'+v)

    def test_fee_extremes(self):
        for n in (0,-4,1,4999,5000,15000,10**60+5000):
            for rate in (-1,0,1,25,9999):
                want = max(1,(n*rate+5000)//10000) if min(n,rate)>0 else 0
                self.assertEqual(posting.compute_fee_minor(n,rate,'JPY'),want)

    def test_batch_partial_failure(self):
        book = accounts.AccountBook()
        for name in 'ab':
            book.open_account(name,name,'ASSET','USD',True)
        eng = engine.LedgerEngine(book)
        eng.post_batch([entry('0',11)])
        bad = JournalEntry('2','2026-01-10','missing',(Posting('a',-1,'USD'),Posting('c',1,'USD')))
        with self.assertRaises(UnknownAccountError):
            eng.post_batch([entry('1',15),bad],idempotency_key='z')
        self.assertEqual((book.get('a').balance_minor,book.get('b').balance_minor),(11,-11))
        self.assertEqual(len(eng.audit_log),1)
        self.assertEqual(len(eng.journal),1)
        eng.post_batch([entry('3',-4)],idempotency_key='z').append('changed')
        self.assertEqual(eng.post_batch([entry('4',100)],idempotency_key='z'),['3'])
        self.assertEqual((book.get('a').balance_minor,len(eng.audit_log)),(7,2))

    def test_bom_csv(self):
        self.path.write_text('\ufefftx_id,date,amount,currency,reference\r\nA,2024-02-29,-0.001,bhd,"a,b"\r\n')
        self.assertEqual(reconcile.load_bank_csv(self.path),[BankRow('A','2024-02-29',-1,'BHD','a,b')])

    def test_bad_statement(self):
        header = 'tx_id,date,amount,currency,reference\n'
        good = 'T,2024-02-29,3,USD,ref\n'
        for data in (header+good*2, header+good[1:], header+good.replace('2024','2023'),
                     header+good.replace(',3,',',nan,'), 'tx_id,date,amount,reference\n'):
            self.path.write_text(data)
            with self.assertRaises(ReconcileError):
                reconcile.load_bank_csv(self.path)

    def test_reconcile_priority(self):
        entries = [entry('z', 20, ref='ref'),entry('x', 20, 'BHD',ref='ref'),entry('a',20,ref='ref')]
        bank = [BankRow('1','2024-02-29',20,'USD',''),BankRow('2','2024-03-02',17,'USD','ref')]
        result = reconcile.reconcile_statement(tuple(entries),bank)
        self.assertEqual(result['discrepancies'],[dict(entry_id='a', bank_id='2', diff_minor=-3,bank_minor=17,ledger_minor=20)])
        self.assertEqual(result['matched'],[dict(entry_id='z',bank_id='1',match_type='amount_date')])
        self.assertEqual(result['unmatched_ledger'],['x'])
        self.assertEqual([e.entry_id for e in entries],['z','x','a'])
        self.assertEqual(len(bank),2)

    def test_negative_window(self):
        with self.assertRaises(ValueError):
            reconcile.reconcile_statement([],[],-1)

    def test_reconcile_cli_errors(self):
        base = ['reconcile','missing','--ledger','no-file']
        for args, rc in [(base,1), (base[:2],2), (base+['--window','-2'],2), (base+['--window','X'],2)]:
            code,out,err = cli.run_cli(args)
            self.assertEqual((code,out,bool(err)),(rc,'',True))

    def test_currency_totals(self):
        b = accounts.AccountBook()
        for i,(amount,code) in enumerate(((3,'JPY'),(4,'EUR'),(-3,'JPY'),(-5,'USD'))):
            b.open_account(str(i),'X','ASSET',code,True,amount)
        self.assertEqual(list(reports.currency_totals(b).items()),[('EUR',4),('JPY',0),('USD',-5)])

    def test_allocation_exact(self):
        rng = random.Random(521)
        for n in (1,2,0,-5,17,-10**40+1):
            for w in ([1,1,1], [0,9,9,0], [rng.randint(1,99) for _ in range(14)]):
                saved = w.copy()
                q,r = zip(*(divmod(abs(n)*x,sum(w)) for x in w))
                order = sorted(range(len(w)), key=lambda i:-r[i])
                winners = order[:abs(n)-sum(q)]
                self.assertEqual(money.allocate_minor(n,w), [(v+int(i in winners))*(-1 if n<0 else 1) for i,v in enumerate(q)])
                self.assertEqual(w,saved)

    def test_allocation_errors(self):
        for weights in ([], [0,0], [-1,2], [1,1.5], ['1',2]):
            with self.assertRaises(ValueError):
                money.allocate_minor(7,weights)

    def test_running_balances(self):
        item = JournalEntry('J','2024-02-29','mixed',(Posting('a',4,'USD'),Posting('a',-1,'USD'),Posting('b',-3,'USD')))
        skip = JournalEntry('K','2024-02-29','skip',())
        self.assertEqual(reports.running_balances([item,skip,entry('L',-6)],'a',10), [('J',13),('L',7)])

    def test_bank_roundtrip(self):
        rows = [BankRow('T','2024-02-29',-51,'KWD','a,"b'),BankRow('U','2024-03-01',0,'JPY','')]
        text = export.export_bank_csv(iter(rows))
        self.assertEqual(text,'tx_id,date,amount,currency,reference\nT,2024-02-29,-0.051,KWD,"a,""b"\nU,2024-03-01,0,JPY,\n')
        self.path.write_text(text)
        self.assertEqual(reconcile.load_bank_csv(self.path),rows)

    def test_reverse(self):
        source = entry('X',42,'BHD','ref')
        self.assertEqual(engine.reverse_entry(source,'Y','2024-05-03'),entry('Y',-42,'BHD','ref','2024-05-03'))
        self.assertEqual(source,entry('X',42,'BHD','ref'))

    def test_monthly(self):
        rows = [entry('J',-1),entry('K',7,'EUR'),entry('L',1),entry('M',-4,day='2023-02-28')]
        self.assertEqual(reports.monthly_totals(iter(rows)), [('2023-02','USD',-4),('2024-02','EUR',7),('2024-02','USD',0)])

    def test_counts(self):
        raw = dict(matched=[dict(match_type='exact')], discrepancies=[{},{}], unmatched_bank=['a'], unmatched_ledger=[])
        original = json.dumps(raw)
        self.assertEqual(reconcile.reconciliation_counts(raw),dict(exact=1,amount_date=0,discrepancies=2,unmatched_bank=1,unmatched_ledger=0))
        self.assertEqual(json.dumps(raw),original)

    def test_monthly_cli(self):
        self.path.write_text(export.export_journal_json([entry('J',-1),entry('K',4,'EUR')]))
        rc,out,err = cli.run_cli(['monthly','--ledger',str(self.path)])
        self.assertEqual((rc,err),(0,''))
        self.assertEqual(json.loads(out),[['2024-02','EUR',4],['2024-02','USD',-1]])
        self.path.write_text('{')
        self.assertEqual(cli.run_cli(['monthly','--ledger',str(self.path)])[0],1)
        self.assertEqual(cli.run_cli(['monthly','--ledger'])[0],2)
