"""A proved amount-only fee is not a missing-quantity work item.

Original fields stay blank. The single monetary row is an internal accounting
basis only; it is never presented as a printed quantity or unit price.
"""
import copy
import re
from native_cover_evidence import compact, integer

PROOF_KEY = '原本金額行の根拠'


def matches(row, proof, source):
    return (isinstance(proof, dict) and proof.get('kind') == 'printed_amount_only_fee'
        and proof.get('source_sha256') == source.get('id')
        and row.get('原本ID') == source.get('id')
        and re.fullmatch(r'[a-f0-9]{64}', str(source.get('id', ''))) is not None
        and compact(row.get('品名')) == compact(proof.get('name'))
        and re.fullmatch('諸経費|法定福利費', compact(row.get('品名'))) is not None
        and integer(row.get('ページ')) == proof.get('page')
        and integer(row.get('原価金額')) == proof.get('amount')
        and proof.get('amount', 0) > 0
        and all(row.get(key) in (None, '') for key in ('数量', '単位', '原価単価'))
        and compact(proof.get('evidence')).replace(',', '')
            == compact(proof.get('name'))+str(proof.get('amount')))


def verified(row, source):
    proof = row.get(PROOF_KEY)
    return (matches(row, proof, source)
            and proof in source.get('native_amount_line_proofs', []))


def attach(row, source):
    found = [proof for proof in source.get('native_amount_line_proofs', []) if matches(row, proof, source)]
    if len(found) == 1:
        row[PROOF_KEY] = copy.deepcopy(found[0])
        # This is our explanation of blank fields, not a quotation from the
        # original's notes. Keep it out of the descriptive evidence comparison.
        # Actual source notes (including an identical literal) remain intact.
        if (isinstance(row.get('原本備考'), str)
                and isinstance(row.get('自動補足後の備考'), str)
                and row.get('備考') == row['自動補足後の備考']):
            row['備考'] = row['原本備考']
        row['原本照合の表示補足'] = '原本は金額のみ（数量・単価の記載なし）'


def pricing_rows(rows, source_map):
    result = copy.deepcopy(rows)
    for row in result:
        if verified(row, source_map.get(row.get('原本ID'), {})):
            row['__amount_only_calculation'] = True
            row['__amount_only_original'] = {key: row.get(key) for key in ('数量', '単位', '原価単価')}
            row.update(数量=1, 単位='式', 原価単価=row['原価金額'])
    return result


def restore_original_fields(rows):
    for row in rows:
        if row.get('__amount_only_calculation') is True and isinstance(row.get('__amount_only_original'), dict):
            row.update(row['__amount_only_original'])
            row['見積単価'] = ''
    return rows
