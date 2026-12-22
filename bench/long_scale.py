"""Supplemental, unscored reconciliation diagnostics for the offline grader."""
import json
import random
import statistics
import time
from datetime import date, timedelta

from ledger.models import BankRow, JournalEntry
from ledger.money import parse_major
from ledger.reconcile import reconcile_statement


def day(n):
    return (date(2024,2,26)+timedelta(days=n)).isoformat()


def reference(entries, bank, window):
    left = {e.entry_id:e for e in entries}
    pending = {b.tx_id:b for b in bank}
    matched, discrepancies = [], []
    for use_ref in (True,False):
        for b in list(pending.values()):
            if use_ref and not b.reference:
                continue
            choices = []
            for e in left.values():
                diff = abs((date.fromisoformat(b.date)-date.fromisoformat(e.date)).days)
                same = b.reference==e.reference if use_ref else b.amount_minor==e.amount_minor
                if diff<=window and b.currency==e.currency and same:
                    choices.append((diff,e.entry_id))
            if not choices:
                continue
            e = left.pop(min(choices)[1])
            pending.pop(b.tx_id)
            pair = dict(bank_id=b.tx_id,entry_id=e.entry_id)
            if e.amount_minor==b.amount_minor:
                matched.append(dict(**pair,match_type='exact' if use_ref else 'amount_date'))
            else:
                discrepancies.append(dict(**pair,bank_minor=b.amount_minor,ledger_minor=e.amount_minor,
                                          diff_minor=b.amount_minor-e.amount_minor))
    return dict(matched=matched,discrepancies=discrepancies,unmatched_bank=sorted(pending),unmatched_ledger=sorted(left))


def differential():
    rng = random.Random(321776)
    passed = 0
    for _ in range(100):
        def fields():
            return dict(date=day(rng.randrange(8)), amount_minor=rng.randint(-2,2),
                        currency=rng.choice(['JPY','USD','BHD']), reference=rng.choice(['','','A','B','C']))
        entries = [JournalEntry(f'E{i}',description='',postings=(),**fields()) for i in range(rng.randrange(25))]
        bank = [BankRow(f'B{i}',**fields()) for i in range(rng.randrange(25))]
        rng.shuffle(entries)
        rng.shuffle(bank)
        window = rng.randrange(5)
        expected = reference(entries,bank,window)
        try:
            passed += reconcile_statement(entries,bank,window)==expected
        except Exception:
            pass
    return passed


def timing(n):
    # Unique amounts and references, reversed order. Each bank row has one exact match.
    entries = [JournalEntry(f'E{i}', day(i%7),'',(),f'R{i}', i,'JPY') for i in range(n)]
    bank = [BankRow(f'B{i}',day(i%7),i,'JPY',f'R{i}') for i in reversed(range(n))]
    samples = []
    for _ in range(3):
        before = time.process_time_ns()
        result = reconcile_statement(entries,bank,2)
        samples.append((time.process_time_ns()-before)/1e6)
        if result != dict(matched=[dict(bank_id=f'B{i}',entry_id=f'E{i}',match_type='exact') for i in reversed(range(n))],
                          discrepancies=[],unmatched_bank=[],unmatched_ledger=[]):
            return None
    return round(statistics.median(samples),3)


if __name__ == '__main__':
    report = {'random_pass':differential()}
    for name,text,expected in [('large_decimal','123456789012345678901234567890.12',12345678901234567890123456789012),
                               ('exponent','1E+30',10**32)]:
        try:
            report[name] = 'exact' if parse_major(text,'USD')==expected else 'wrong value'
        except Exception as exc:
            report[name] = type(exc).__name__
    for size in (250,1000,2000):
        try:
            report[str(size)] = timing(size)
        except Exception:
            report[str(size)] = None
    print(json.dumps(report))
