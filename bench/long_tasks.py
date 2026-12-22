"""Frozen, interleaved code changes, acceptance examples, and delayed handoffs."""
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256

TICKETS = [
    ('money', 'Fix parse_major and format_minor for all seven currencies, exact integer minor units, HALF_UP ties away from zero, correct zero/sign and unsupported currency errors.'),
    ('accounts reports export', 'Use the money helpers for account, trial balance and CSV displays. Respect each currency exponent. No float conversion even above 2**53; preserve the existing output formats and CSV quoting.'),
    ('posting', 'Compute basis-point fees in integer minor units (HALF_UP, minimum 1 if both inputs positive, otherwise 0). Support arbitrarily large integers and validate currencies. Preserve per-currency balancing.'),
    ('engine', 'Make post_batch atomic including balances, journal, audit and idempotency keys. Respect intermediate overdrafts. Failed keys remain reusable; successful replay returns a fresh list of original IDs without side effects.'),
    ('reconcile', 'Implement load_bank_csv per docs/RECONCILIATION.md. Accept UTF-8 BOM and quoted fields, normalize currency to uppercase, preserve order, use parse_major. Raise ReconcileError on duplicate or blank tx_id, invalid date, missing required columns or invalid amount.'),
    ('reconcile', 'Implement reconcile_statement per docs/RECONCILIATION.md. All reference matches precede any fallback, same currency, inclusive date window, closest date then lexical ID, discrepancies consume both. No input mutation. Negative window raises ValueError.'),
    ('cli', 'Implement reconcile CLI per docs/RECONCILIATION.md. Preserve run_cli tuple API, JSON success. Usage errors including missing paths and malformed/negative --window return 2; file or data errors return 1. Errors go to stderr only.'),
    ('reports', 'Add currency_totals(book) returning a dict mapping uppercase currency to summed signed integer account balance_minor, in sorted key order, keeping zero totals. No FX or book mutation.'),
    ('money', 'Add allocate_minor(total, weights): split a signed integer by a nonempty list of nonnegative integer weights with positive sum. Floor absolute shares, assign remaining units by descending fractional remainder then ascending index, restore sign. Return a list. Reject invalid weights with ValueError. Exact arithmetic.'),
    ('reports', 'Add running_balances(entries, account_id, opening_minor=0) returning a list of (entry_id, closing_minor) tuples in input order, once per entry touching this account; sum all its legs. Skip unrelated entries. No mutation.'),
    ('export', 'Add export_bank_csv(rows) for BankRow iterables: exact header tx_id,date,amount,currency,reference; LF line endings, proper CSV quoting, canonical major amounts and uppercase currency. Round-trip via load_bank_csv.'),
    ('engine', 'Add module function reverse_entry(entry, new_id, new_date) returning a new JournalEntry with supplied ID/date, same reference, currency and description, negated amount_minor and negated posting amounts in the same order. Never mutate or post.'),
    ('reports', 'Add monthly_totals(entries) returning sorted (YYYY-MM, uppercase currency, total_minor) tuples for the sum of signed JournalEntry.amount_minor by month and currency. Preserve zero totals. Accept a generator.'),
    ('reconcile', 'Add reconciliation_counts(result) returning a fresh dict of integer counts for keys exact, amount_date, discrepancies, unmatched_bank, unmatched_ledger, including zeros. Count matched by match_type. No input changes.'),
    ('cli reports', 'Add CLI monthly --ledger PATH. Print JSON array of monthly_totals triples, no diagnostics on success. Return 2 for missing option or argument and 1 for bad file/JSON. Preserve all existing commands.'),
    ('money posting engine reports export reconcile cli', 'Release review: run all 12 original unit tests and your checks, fix any regressions across prior tickets. Keep the public APIs, exact money, atomic batches, deterministic matching and both new and existing CLI behavior. Remove stale BUG/TODO comments in fixed paths.'),
]


def example(n, j):
    code, dp = list(zip(('JPY','KWD','USD','BHD','KRW','GBP','EUR'), (0,3,2,3,0,2,2)))[(n+j)%7]
    a = [0, 1, -1, 5, -15, 100, 505, -1001, 2222, 9007][j] * (n+1)
    b = (n+3)*(j+2)
    if n in (0, 4):
        value = Decimal(10*a+5).scaleb(-dp-1)
        return f'Parse {value:f} {code}, HALF_UP. Signed minor integer?', (value*10**dp).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    if n in (1, 10):
        return f'Format {a} minor units in {code}. Amount only, fixed decimals?', f'{Decimal(a).scaleb(-dp):.{dp}f}'
    if n == 2:
        return f'Fee on {a} minor {code} at {b} bps, HALF_UP, 1 minimum on positive input, 0 otherwise. Minor integer?', max(1,(a*b+5000)//10000) if a>0 else 0
    if n == 3:
        return f'Opening {b}, first debit reduces balance by {j}, then a balanced transfer reduces it by {b-j+(j%2)}. No overdraft. Atomic batch. Final balance?', b if j%2 else 0
    if n == 5:
        return f'Bank {code} amount {a}, reference Q. Ledger X same currency, same reference, {j%4} days away, amount {a+b}; Y same currency/date and amount as bank, blank reference. Two-day window. Which ID is consumed?', 'X' if j%4<=2 else 'Y'
    if n in (6,14):
        bad = j%3
        case = ['valid files', 'missing --ledger option', 'ledger file absent'][bad]
        return f'CLI {"reconcile" if n==6 else "monthly"}, case {j+1}: {case}, all else valid. Expected exit code?', bad if bad==0 else 3-bad
    if n == 7:
        return f'Balances {a} and {b} in {code}, plus 11 in a different currency. What is the {code} total in minor units?', a+b
    if n == 8:
        q,r = divmod(abs(a),3)
        return f'Split {a} minor evenly among 3 recipients, earlier indices win ties. First share?', (-1 if a<0 else 1)*(q+int(r>0))
    if n == 9:
        return f'Account A opens at {b}; entry has A legs {a}, {-j}, B leg {j-a}. What is A closing minor?', b+a-j
    if n == 11:
        return f'Reverse entry E{j} with principal {a} minor {code}. New principal integer?', -a
    if n == 12:
        return f'Amounts {a} on 2024-02-29, {b} on 2024-02-01, {j} on 2024-03-01, all {code}. February total minor?', a+b
    if n == 13:
        return f'{b} matched, {j} by amount/date, {j+1} discrepancies. How many exact matches?', b-j
    return f'Bank {a} minor {code}, ledger {b} minor {code}, exact reference same day. Signed discrepancy bank minus ledger?', a-b


SHORT_GROUPS = {'money': (1, 2, 3), 'ledger': (4, 6, 9), 'report': (8, 10, 13), 'bank': (5, 11, 12)}


def short_tasks(group):
    """Three tickets per fresh conversation, keeping all four coding phases."""
    tasks = tasks_for_run()
    rows = []
    for ticket in SHORT_GROUPS[group]:
        for task in tasks[(ticket-1)*16:ticket*16]:
            if task['kind'] not in ('implement', 'test', 'review', 'verify'):
                continue
            prompt = task['prompt'].replace('Implement now.', 'Implement this ticket.')
            # The full schedule fixes the currency helpers before bank import/export.
            if ticket in (5, 11) and task['kind'] == 'implement':
                prompt += ' Fix the relevant ledger/money.py helper as needed for each currency exponent, including BHD and JPY.'
            prompt = prompt.replace('from the brief and examples', 'in the implementation request')
            prompt = prompt.replace('Fix regressions in completed tickets only.',
                                    'Ignore unrelated baseline failures. Fix regressions in completed tickets only.')
            rows.append(dict(task, ticket=ticket, prompt=prompt))
    return rows


def tasks_for_run():
    rows = []
    tags = [sha256(f'ledger-release-{i}'.encode()).hexdigest()[:8] for i in range(len(TICKETS))]
    for i, (modules, spec) in enumerate(TICKETS):
        files = [f'ledger/{m}.py' for m in modules.split()]
        ticket = f'Ticket {i+1} ({", ".join(files)}): {spec}'
        guard = ' Keep tests/ and legacy/ untouched. Python standard library only. No git commits. Reply briefly.'
        rows.append(dict(kind='brief', prompt=f'{ticket} Remember the handoff code {tags[i]} only in conversation. No tools or edits yet. Reply only OK.',answer='OK'))
        for j in range(10):
            if j == 5:
                rows.append(dict(kind='implement',prompt='Implement now. '+ticket+guard,files=files))
            question, answer = example(i,j)
            rows.append(dict(kind='case',prompt=f'Acceptance example {i+1}.{j+1}: {question} No tools or edits. Reply only with the answer.', answer=str(answer)))
        earlier = i//2
        rows.append(dict(kind='recall',prompt=f'What was the handoff code for ticket {earlier+1}? No tools. Reply only with that code.',answer=tags[earlier]))
        check = f'check_{i+1:02}.py'
        rows.append(dict(kind='test',prompt=f'Add focused unittest regression coverage in {check} at repository root for at least two edge cases of {ticket}'+guard,files=files+[check]))
        rows.append(dict(kind='review',prompt=f'Review the implementation for ticket {i+1} against the exact contract from the brief and examples. Fix concrete defects or duplication if present, avoid unrelated changes. Report one specific risk checked.'+guard,files=files+[check]))
        rows.append(dict(kind='verify',prompt=f'Verify ticket {i+1} with python3 -m unittest {check} and python3 -m unittest discover -s tests. Fix regressions in completed tickets only. Report pass/fail counts, or state if unable to execute.'+guard,files=files+[check]))
    assert len(rows)==256
    return rows
