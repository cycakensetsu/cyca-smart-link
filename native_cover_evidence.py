"""Physical-page proof, separate from OCR summary labels and amount spelling."""
from collections import Counter
from decimal import Decimal, InvalidOperation
import hashlib
import re
import unicodedata


def compact(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(value or ''))).replace('−', '-')


def number(value):
    if value is None or isinstance(value, bool):
        return None
    text = compact(value).replace(',', '')
    text = re.sub(r'^[¥￥]', '', text)
    text = re.sub(r'円$', '', text)
    try:
        result = Decimal(text)
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def integer(value):
    value = number(value)
    return int(value) if value is not None and value == value.to_integral_value() else None


def summary_conditions(summary, page_count):
    """No values are inferred; an explicit alternate label is kept distinct."""
    page = integer(summary.get('__page_number'))
    def amount(fields):
        present = [(field, summary.get(field)) for field in fields
                   if summary.get(field) not in (None, '')]
        values = [integer(value) for _, value in present]
        if not present:
            return dict(state='missing', value=None)
        if None in values:
            return dict(state='invalid', value=None)
        if len(set(values)) != 1:
            return dict(state='conflict', value=None)
        return dict(state='known', value=values[0])
    net = amount(('改小計', '税抜合計'))
    tax = amount(('消費税',))
    gross = amount(('工事費計', '税込合計'))
    page_state = ('missing' if summary.get('__page_number') in (None, '') else
                  'known' if page is not None and 1 <= page <= page_count else 'invalid')
    values = [entry['value'] for entry in (net, tax, gross)]
    coherent = None not in values and values[0] + values[1] == values[2]
    return dict(page=dict(state=page_state, value=page), net=net, tax=tax,
                gross=gross, coherent=coherent)


def bands(page):
    result = []
    for word in sorted(page.get_text('words'), key=lambda w: ((w[1]+w[3])/2, w[0])):
        y = (word[1]+word[3])/2
        if not result or abs(result[-1]['y']-y) > 3:
            result.append(dict(y=y, words=[]))
        result[-1]['words'].append(word)
    for band in result:
        band['words'].sort(key=lambda w: w[0])
        band['tokens'] = [compact(w[4]) for w in band['words']]
        band['text'] = ''.join(band['tokens'])
    return result


TOTAL_LABELS = {
    'net': r'(?:税抜(?:き)?合計|税別合計|工事金額\(税抜\))',
    'tax': r'消費税(?:\((?:8|10)%\))?',
    'gross': r'(?:税込(?:み)?合計|合計\(税込\))',
}


def printed_totals(lines):
    result = {}
    for field, label in TOTAL_LABELS.items():
        found = []
        for index, band in enumerate(lines):
            match = re.fullmatch(label+r'[:：]?[¥￥]?(-?[\d,]+)(?:円)?', band['text'])
            if match:
                found.append((index, integer(match[1]), band['text']))
        if len(found) != 1 or found[0][1] is None:
            return None
        index, value, evidence = found[0]
        result[field] = value
        result[field+'_index'] = index
        result[field+'_evidence'] = evidence
    if not (result['net_index'] < result['tax_index'] < result['gross_index']
            and result['net'] >= 0 and result['tax'] >= 0
            and result['net']+result['tax'] == result['gross']):
        return None
    return result


def detail_tuple(band):
    tokens = band['tokens']
    if len(tokens) < 5:
        return None
    qty, unit, price, amount = tokens[-4:]
    q, p, a = number(qty), number(price), integer(amount)
    if q is None or q <= 0 or p is None or a is None or not unit or number(unit) is not None:
        return None
    # Separate printed fields must occupy distinct, ordered physical words.
    words = band['words'][-4:]
    if any(left[2] > right[0]+1 for left, right in zip(words, words[1:])):
        return None
    from markup_rules import line_amount
    if line_amount(q, p) != a:
        return None
    return (''.join(tokens[:-4]), q, unit, p, a)


def row_tuple(row):
    return (compact(row.get('品名'))+compact(row.get('仕様')),
            number(row.get('数量')), compact(row.get('単位')),
            number(row.get('単価')), integer(row.get('金額')))


def amount_tuple(band):
    if len(band['tokens']) < 2:
        return None
    amount = integer(band['tokens'][-1])
    name = ''.join(band['tokens'][:-1])
    return (name, amount) if name and amount is not None else None


def priced(band):
    return (sum(number(token) is not None for token in band['tokens']) >= 3
            or amount_tuple(band) is not None
            or bool(re.search(r'[¥￥]-?\d|\d[\d,]*円|\d{1,3}(?:,\d{3})+', band['text']))
            or bool(re.search(r'[^\d,./:-][¥￥]?-?\d[\d,]*(?:円)?(?:\([^)]*\))?$', band['text'])))


def metadata(band):
    # A metadata label must be explicit. Unlabelled priced material is rejected.
    if re.fullmatch(r'試験専用QA-\d+\d+/\d+', band['text']):
        return True
    if re.search(r'[¥￥]-?\d|\d[\d,]*円|\d{1,3}(?:,\d{3})+', band['text']):
        return False
    if priced(band) and not re.search(r'(?:見積番号:QA-\d+|発行日:\d{4}[/.-]\d{1,2}[/.-]\d{1,2})$', band['text']):
        return False
    if detail_tuple(band) is not None or amount_tuple(band) is not None or sum(number(token) is not None for token in band['tokens']) >= 3:
        return False
    return bool(re.match(r'^(?:工事名|見積番号|見積元|発行日|宛名)[:：]', band['text'])
                or re.fullmatch(r'試験専用QA-\d+\d+/\d+', band['text']))


def amount_only_supported(name, amount):
    return (type(amount) is int
            and (amount > 0 and compact(name) in ('諸経費', '法定福利費')
                 or amount < 0 and compact(name) == '端数調整'))


def prove(data, source_name, records, summaries, *, explain=False, recover_cover_amounts=False):
    import fitz
    proofs, diagnostics = [], []
    def note(reason, page=None, status='unverified'):
        diagnostics.append(dict(status=status, reason=reason, page=page))
    with fitz.open(stream=data, filetype='pdf') as doc:
        pages = [bands(page) for page in doc]
    own = [(i, row) for i, row in enumerate(records) if row.get('__source_name') == source_name]
    if not own or any(integer(row.get('__page_number')) is None
        or not 1 <= integer(row.get('__page_number')) <= len(pages) for _, row in own):
        note('record_page_unverified')
        return dict(proofs=proofs, diagnostics=diagnostics) if explain else proofs
    if any(integer(row.get('金額')) is None for _, row in own):
        note('record_amount_unverified')
        return dict(proofs=proofs, diagnostics=diagnostics) if explain else proofs
    ocr_checks = []
    for summary in summaries:
        if summary.get('__source_name') != source_name:
            continue
        if summary.get('原本合計根拠'):
            continue
        checks = summary_conditions(summary.get('__ocr_summary_original', summary), len(pages))
        ocr_checks.append(checks)
        for field in ('page', 'net', 'tax', 'gross'):
            if checks[field]['state'] != 'known':
                note('ocr_'+field+'_'+checks[field]['state'], checks['page']['value'], 'ocr_unverified')
        if all(checks[k]['state'] == 'known' for k in ('net', 'tax', 'gross')) and not checks['coherent']:
            note('ocr_totals_incoherent', checks['page']['value'], 'ocr_unverified')
    covers = [(i+1, totals) for i, page in enumerate(pages) if (totals := printed_totals(page))]
    if not covers:
        note('physical_cover_totals_unverified')
    if covers and covers[0][0] != 1:
        note('physical_document_scope_unverified')
        return dict(proofs=[], diagnostics=diagnostics) if explain else []
    accounted = set()
    source_hash = hashlib.sha256(data).hexdigest()
    vendors = {str(row.get('見積元') or '').strip() for _, row in own} - {'', '不明', 'unknown'}
    for page, totals in covers:
        ledger = [(i, row) for i, row in own if integer(row['__page_number']) == page]
        expected = Counter((compact(row.get('品名'))+compact(row.get('仕様')), integer(row['金額']))
                           for _, row in ledger)
        actual, amount_only, physical_names, valid = [], {}, {}, True
        lines = pages[page-1]
        for j, band in enumerate(lines):
            if j in (totals['net_index'], totals['tax_index'], totals['gross_index']):
                continue
            if metadata(band):
                continue
            pair = amount_tuple(band)
            if (j < totals['net_index'] and pair is not None
                    and pair[0] in ('御見積金額(税込)', '見積金額(税込)')
                    and pair[1] == totals['gross']):
                continue
            printed = detail_tuple(band)
            if pair is not None:
                if j >= totals['net_index']:
                    valid = False
                pair = (printed[0], printed[4]) if printed else pair
                actual.append(pair)
                physical_names[pair] = ' '.join(band['tokens'][:-4] if printed else band['tokens'][:-1])
                if not printed:
                    amount_only[pair] = band['text']
            elif priced(band):
                valid = False
            elif len(band['tokens']) == 1 and number(band['tokens'][0]) is not None:
                previous = lines[j-1]['text'] if j else ''
                if not (j < totals['net_index'] and previous in ('御見積金額(税込)', '見積金額(税込)')
                        and integer(band['tokens'][0]) == totals['gross']):
                    valid = False
        def financial(name):
            return bool(re.search('諸経費|運搬|福利|処分|養生|値引|調整|荷揚', name))
        actual_counter = Counter(actual)
        missing = [pair for pair in actual if financial(pair[0]) and not expected[pair]]
        can_recover = (recover_cover_amounts and len(covers) == 1 and bool(missing) and len(vendors) == 1
                       and all(pair in amount_only and amount_only_supported(*pair) for pair in missing)
                       and all(sum(other[0] == pair[0] for other in actual) == 1 for pair in missing))
        if (not valid or (not ledger and not can_recover) or len(expected) != len(ledger)
                or any(count != 1 for count in actual_counter.values())
                or any(actual_counter[pair] != count for pair, count in expected.items())
                or (missing and not can_recover)
                or sum(amount for _, amount in actual) != totals['net']):
            note('physical_cover_ledger_incomplete', page)
            continue
        # A correct reading (or its cache) may already omit the two aggregates.
        # Absent trade ledger entries only participate in the physical proof.
        trades = []
        for pair in actual:
            if financial(pair[0]):
                continue
            found = [(i, row) for i, row in ledger
                     if (compact(row.get('品名'))+compact(row.get('仕様')), integer(row['金額'])) == pair]
            trades.append(found[0] if found else (None, dict(品名=physical_names[pair],金額=pair[1])))
        labels = {compact(row.get('品名')): (i, row) for i, row in trades}
        if len(trades) < 2 or len(labels) != len(trades):
            note('cover_sections_ambiguous', page)
            continue
        end = min([p for p, _ in covers if p > page] or [len(pages)+1])
        later = [(i, row) for i, row in own if page < integer(row['__page_number']) < end]
        groups = {label: [] for label in labels}
        used, checks, valid = set(), [], True
        for physical_page in range(page+1, end):
            active, section, found, footer = False, None, [], False
            for band in pages[physical_page-1]:
                text = band['text']
                if text == '工事項目数量単位単価金額':
                    if active or footer: valid = False
                    active = True
                    continue
                if not active:
                    if footer and not re.fullmatch(r'試験専用QA-\d+\d+/\d+', text):
                        valid = False
                    if not metadata(band) and priced(band): valid = False
                    continue
                if text in labels:
                    section = text
                    continue
                subtotal = re.fullmatch(r'(?:作業代)?小計(?:\(税抜\))?[:：]?[¥￥]?([\d,]+)(?:円)?', text)
                if subtotal:
                    amount = integer(subtotal[1])
                    if not found or sum(integer(row['金額']) for _, row in found) != amount: valid = False
                    checks.append(dict(status='matched', blocking=False, page=physical_page, scope='page', section='',
                        printed_subtotal=amount, computed_subtotal=sum(integer(row['金額']) for _, row in found),
                        difference=0, reason='原本の物理列・区分・全行・印字小計を照合しました。',
                        printed_evidence=text, method='native_geometry',
                        row_evidence=[dict(page=physical_page, name=r['品名'], amount=integer(r['金額']),
                                           evidence=str(row_tuple(r))) for _, r in found]))
                    active, footer = False, True
                    continue
                physical = detail_tuple(band)
                matches = [(i, row) for i, row in later if integer(row['__page_number']) == physical_page
                           and physical is not None and row_tuple(row) == physical]
                if section is None or len(matches) != 1 or matches[0][0] in used:
                    valid = False
                    continue
                index, row = matches[0]
                used.add(index); found.append((index, row)); groups[section].append((index, row))
            if active or not footer: valid = False
        if not valid or used != {i for i, _ in later}:
            note('detail_evidence_incomplete', page)
            continue
        if not all(len(groups[label]) >= 2 and sum(integer(row['金額']) for _, row in groups[label])
                   == integer(cover['金額']) for label, (_, cover) in labels.items()):
            note('section_totals_mismatch', page)
            continue
        fees = []
        for index, row in ledger:
            pair = (compact(row.get('品名'))+compact(row.get('仕様')), integer(row['金額']))
            blank_amount_fields = all(row.get(k) in (None, '') for k in ('数量', '単位', '単価'))
            accounting_adjustment = (pair[0] == '端数調整' and integer(row.get('数量')) == 1
                                     and compact(row.get('単位')) == '式'
                                     and (row.get('単価') in (None, '') or integer(row.get('単価')) == pair[1]))
            if (pair in amount_only and amount_only_supported(row.get('品名'), pair[1])
                    and (blank_amount_fields or accounting_adjustment)):
                fees.append(dict(index=index, kind='printed_amount_only_fee', page=page,
                    name=row['品名'], amount=integer(row['金額']), evidence=amount_only[pair],
                    source_sha256=source_hash))
        recovered = [
            dict(品名=physical_names[pair], 金額=pair[1], 見積元=next(iter(vendors)), 工事種別='諸経費',
                 __source_name=source_name, __page_number=page, 抽出元テキスト範囲=amount_only[pair],
                 __summary_only=True, __native_amount_line=dict(
                     kind='printed_amount_only_fee', page=page, name=physical_names[pair], amount=pair[1],
                     evidence=amount_only[pair], source_sha256=source_hash, recovered_from_original=True))
            for pair in missing
        ]
        accounted.update(i for i, _ in ledger)
        accounted.update(used)
        note('matched_physical_original', page, 'matched')
        proofs.append(dict(cover_page=page, removed=[r for i, r in trades if i is not None],
            removed_indices=[i for i, _ in trades if i is not None], checks=checks, original_totals=totals,
            amount_only_rows=fees, recovered_rows=recovered, ocr_checks=ocr_checks,
            original_ledger=[dict(name=physical_names[pair], amount=pair[1]) for pair in actual],
            source_sha256=source_hash,
            sections=[dict(label=labels[label][1]['品名'], rows=[r for _, r in group],
                           row_indices=[i for i, _ in group]) for label, group in groups.items()],
            groups=[dict(name=row['品名'], amount=integer(row['金額']), cover_page=page,
                         detail_pages=sorted({integer(r['__page_number']) for _, r in groups[label]}))
                    for label, (_, row) in labels.items()]))
    if proofs and (len(proofs) != len(covers) or accounted != {i for i, _ in own}):
        proofs = []
        note('physical_document_scope_unverified')
    return dict(proofs=proofs, diagnostics=diagnostics) if explain else proofs
