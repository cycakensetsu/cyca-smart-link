"""Reconcile cover-only financial lines and verified aggregate trade headings.

No fee is generated from a residual. All decisions retain the source/page and
printed evidence. Ambiguous aggregates and shared expenses remain for review.
"""
import re
from decimal import Decimal, InvalidOperation


def _integer(value):
    try:
        n=Decimal(str(value).replace(',',''))
        return int(n) if n.is_finite() and n==n.to_integral_value() else None
    except (InvalidOperation,ValueError): return None


def _name(value):
    return re.sub(r'\s|一式','',str(value or ''))


def _item_key(value):
    # "工事" / "工事費" are the same heading, not different ledger entries.
    return re.sub(r'費$', '', re.sub(r'[（）()・、]', '', _name(value)))


def reconcile_printed_totals(summary):
    """Keep a printed discounted net total, repairing labels only with evidence."""
    import unicodedata
    out=dict(summary)
    text=re.sub(r'\s+','',unicodedata.normalize('NFKC',str(summary.get('抽出元テキスト範囲') or ''))).replace(',','')
    gross=[int(v) for v in re.findall(r'税込(?:み)?(?:合計|金額)?[:：]?[¥￥]?(\d+)',text)]
    nets=[int(v) for v in re.findall(r'(?:改小計|税抜合計|工事費計|(?<!小)合計)[:：]?[¥￥]?(\d+)',text)]
    tax=_integer(summary.get('消費税'));before=_integer(summary.get('小計'));discount=_integer(summary.get('端数調整'))
    declared=_integer(summary.get('工事費計'))
    printed_net=None
    if before is not None and discount is not None and discount<0:
        candidate=before+discount
        before_printed=bool(re.search(r'(?:小計|工事費合計|合計)[:：]?[¥￥]?'+str(before)+r'(?!\d)',text))
        if (candidate in nets and before_printed and _printed_discount(summary,discount)
                and (not gross or (tax is not None and candidate+tax in gross))):
            printed_net=candidate
            # A separately printed inclusive total is required to relabel it.
            # The original net figure is never promoted to a gross by arithmetic.
            if declared==candidate or (tax is not None and declared==candidate+tax and declared in nets):
                out['改小計']=candidate
    if not gross or not nets or tax is None:return out
    n=printed_net if printed_net is not None else next((v for v in nets if v+tax in gross),None)
    if n is None:return out
    g=n+tax
    # The explicit inclusive figure and explicit tax must independently agree.
    # When a discount exists, both its printed amount and subtotal must agree too.
    coherent=(g in gross and (discount in (None,0) or (before is not None and before+discount==n
              and str(abs(discount)) in text and bool(re.search('値引|調整|出精',text)))))
    if coherent:
        out.update(改小計=n,工事費計=g)
    return out


def _printed_discount(summary, adjustment):
    """An explicitly negative, labelled source figure; never a residual."""
    import unicodedata
    text=re.sub(r'\s+','',unicodedata.normalize('NFKC',str(summary.get('抽出元テキスト範囲') or ''))).replace(',','')
    return bool(re.search(r'(?:値引き?|端数調整|出精|調整)[^\d\-−▲△]{0,15}(?:1(?:\.0+)?式[^\d\-−▲△]{0,5})?[-−▲△]'+str(abs(adjustment))+r'(?!\d)',text))


def _coherent_net(summary):
    net=_integer(summary.get('改小計',summary.get('税抜合計')))
    tax=_integer(summary.get('消費税'));gross=_integer(summary.get('工事費計'))
    return net if net is not None and tax is not None and gross==net+tax else None


def _printed_row(row):
    import unicodedata
    text=re.sub(r'[,\s]','',unicodedata.normalize('NFKC',str(row.get('抽出元テキスト範囲') or '')))
    name=_name(unicodedata.normalize('NFKC',str(row.get('品名') or '')))
    amount=_integer(row.get('金額'))
    return bool(name and name in text and amount is not None
                and re.search(r'(?<!\d)'+str(abs(amount))+r'(?!\d)',text))


def reconcile_financial_pages(records,summaries,source_name):
    """Recognize a mislabelled cover and standalone repeated total by evidence.

    Never match arbitrary subsets or replace prices with a residual. Require a
    complete physical page, coherent independently printed net/tax/gross and
    printed row evidence. Ambiguous pages remain blocked for original review.
    """
    output=[dict(r) for r in records];summaries=[dict(s) for s in summaries]
    scoped=[r for r in output if r.get('__source_name')==source_name]
    for summary in summaries:
        if summary.get('__source_name')!=source_name or summary.get('__page_role')!='detail_page':continue
        page=_integer(summary.get('__page_number'));net=_coherent_net(summary)
        if page is None or net is None:continue
        cover=[r for r in scoped if _integer(r.get('__page_number'))==page]
        values=[_integer(r.get('金額')) for r in cover]
        if not values or any(v is None for v in values) or sum(values)!=net:continue
        trades=[r for r in cover if not re.search('諸経費|運搬|福利|処分|養生|値引|調整|荷揚',_name(r.get('品名')))]
        if (len(trades)!=1 or not _printed_row(trades[0]) or _integer(trades[0].get('数量'))!=1
                or trades[0].get('単位')!='式' or not re.search('工事|製品代計',_name(trades[0].get('品名')))):continue
        later=[r for r in scoped if _integer(r.get('__page_number'))==page+1]
        amounts=[_integer(r.get('金額')) for r in later]
        next_has_totals=any(s.get('__source_name')==source_name and _integer(s.get('__page_number'))==page+1
                            and (_coherent_net(s) is not None or s.get('__page_role') in ('cover_summary_page','summary_page')) for s in summaries)
        if not next_has_totals and len(later)>1 and all(v is not None for v in amounts) and sum(amounts)==_integer(trades[0]['金額']):
            summary['__page_role']='cover_summary_page'
            summary['ページ種別']='cover_summary_page'
            summary['__normalization']='印字された表紙の内訳・税抜税・税込と次の明細全ページを照合'
    declared={_coherent_net(s) for s in summaries if s.get('__source_name')==source_name
              and s.get('__page_role') in ('cover_summary_page','summary_page')}
    declared.discard(None)
    for row in list(scoped):
        # A bare repeated total has no quantity/unit/rate and no service name.
        if (not re.fullmatch(r'御?見積(?:総)?金額',_name(row.get('品名')))
                or any(row.get(k) not in (None,'') for k in ('数量','単位','単価')) or not _printed_row(row)):continue
        amount=_integer(row.get('金額'));page=_integer(row.get('__page_number'))
        if page is None or amount not in declared or len([r for r in scoped if _integer(r.get('__page_number'))==page])!=1:continue
        covers=[s for s in summaries if s.get('__source_name')==source_name and s.get('__page_role') in ('cover_summary_page','summary_page')
                and (_integer(s.get('__page_number')) or 0)<page]
        if not covers:continue
        first=max(_integer(s['__page_number']) for s in covers)
        if not any(_integer(s['__page_number'])==first and _coherent_net(s)==amount for s in covers):continue
        last=min((_integer(s.get('__page_number')) for s in summaries if s.get('__source_name')==source_name
                  and s.get('__page_role') in ('cover_summary_page','summary_page') and (_integer(s.get('__page_number')) or 0)>first),default=None)
        other_pages={_integer(r.get('__page_number')) for r in scoped if first<(_integer(r.get('__page_number')) or 0)
                     and (last is None or _integer(r.get('__page_number'))<last) and _integer(r.get('__page_number'))!=page}
        proved=[]
        for other in other_pages:
            detail=[r for r in scoped if _integer(r.get('__page_number'))==other]
            vals=[_integer(r.get('金額')) for r in detail]
            if len(detail)>1 and all(v is not None for v in vals) and sum(vals)==amount:proved.append(other)
        if proved:output.remove(row)
    return output,summaries


def reconcile_sections(records, summaries, source_name, *, allow_aggregate_removal=True):
    output=[dict(r) for r in records]
    for row in output:
        amount=_integer(row.get('金額'))
        unit=str(row.get('単位') or '')
        if (row.get('__source_name')==source_name and amount is not None and _integer(row.get('数量'))==1
                and unit and row.get('単価') in (None,'') and _printed_row(row)
                and re.search(r'(?<!\d)1(?:\.0+)?'+re.escape(unit),re.sub(r'\s+','',str(row.get('抽出元テキスト範囲') or '')))):
            row['単価']=amount
            row['__normalization']='原本に明記された数量1'+unit+'・金額を単価へ転記'
        if (row.get('__source_name')==source_name and amount is not None and amount<0
                and (_integer(row.get('__page_number')) or 0)>0
                and re.search('値引|端数調整|出精',str(row.get('品名') or ''))
                and '__native_amount_line' not in row
                and row.get('数量') in (None,'') and row.get('単位') in (None,'')
                and row.get('単価') in (None,'') and _printed_discount(row,amount)):
            row.update(数量=1,単位='式',単価=amount,
                       __normalization='原本の明記された負の値引きを会計上の1式として保持')
        if (row.get('__source_name')==source_name and amount is not None
                and _integer(row.get('数量'))==1 and str(row.get('単位') or '')=='式'
                and row.get('単価') in (None,'')):
            row['単価']=amount
            row['__normalization']='原本の数量1式・金額を単価へ転記'
    for summary in summaries:
        summary=reconcile_printed_totals(summary)
        if summary.get('__source_name')!=source_name:continue
        page=_integer(summary.get('__page_number'))
        if page is None or page<1:continue
        is_cover=summary.get('__page_role') in ('cover_summary_page','summary_page')
        next_cover=min((_integer(s.get('__page_number')) for s in summaries
                        if s.get('__source_name')==source_name
                        and s.get('__page_role') in ('cover_summary_page','summary_page')
                        and (_integer(s.get('__page_number')) or 0)>page),default=None)
        items=summary.get('工事項目') or []
        if not isinstance(items,list):continue
        cover=[r for r in output if r.get('__source_name')==source_name and _integer(r.get('__page_number'))==page]
        later=[r for r in output if r.get('__source_name')==source_name and (_integer(r.get('__page_number')) or 0)>page
               and (next_cover is None or (_integer(r.get('__page_number')) or 0)<next_cover)]
        def common(name):return bool(re.search('諸経費|運搬|福利|処分|養生|値引|調整|荷揚',name))
        trade_items=[i for i in items if isinstance(i,dict) and not common(_name(i.get('工事項目',i.get('品名'))))]
        # Some reads retain the cover ledger and its text but omit the summary
        # item list. A single explicitly printed trade heading, bounded by the
        # next cover, can still be proved by the complete later detail total.
        if is_cover and not items:
            candidates=[r for r in cover if not common(_name(r.get('品名')))
                        and _integer(r.get('数量'))==1 and r.get('単位')=='式'
                        and _integer(r.get('金額')) is not None
                        and _name(r.get('品名')) in _name(r.get('抽出元テキスト範囲'))
                        and str(abs(_integer(r.get('金額')))) in re.sub(r'[,\s]','',str(r.get('抽出元テキスト範囲') or ''))]
            if len(candidates)==1:
                items=[{'工事項目':candidates[0]['品名'],'金額':candidates[0]['金額']}]
                trade_items=items
        for row in cover if is_cover else []:
            name=_name(row.get('品名'));amount=_integer(row.get('金額'))
            item=next((i for i in items if isinstance(i,dict)
                       and (_name(i.get('工事項目',i.get('品名')))==name
                            or _item_key(i.get('工事項目',i.get('品名')))==_item_key(row.get('品名'))
                            or re.sub(r'[（）()・、]','',_name(i.get('工事項目',i.get('品名'))))==
                               re.sub(r'[（）()・、]','',name+_name(row.get('仕様'))))
                       and _integer(i.get('金額'))==amount),None)
            if item is None or amount is None:continue
            details=[r for r in later if _name(r.get('工事種別'))==name]
            values=[_integer(r.get('金額')) for r in details]
            shared=common(name)
            repeated_discounts=[]
            if not shared and len(trade_items)==1:
                all_values=[_integer(r.get('金額')) for r in later]
                if all_values and all(v is not None for v in all_values) and sum(all_values)==amount:
                    # One cover trade can include a hauling/other charge listed
                    # on its detail page under a different classification.
                    # Retain every such detail and remove only its verified sum.
                    details=later;values=all_values
                # A product subtotal excludes the discount repeated below its
                # complete detail page. Prove both printed ledgers and the full
                # net total before discarding either duplicate cover line.
                net=_coherent_net(summary)
                negatives=[r for r in cover if (_integer(r.get('金額')) or 0)<0]
                pairs=[(r,[d for d in later if _name(d.get('品名'))==_name(r.get('品名'))
                          and _integer(d.get('金額'))==_integer(r.get('金額')) and _printed_discount(d,_integer(r['金額']))])
                       for r in negatives if _printed_discount(r,_integer(r['金額']))]
                if (net is not None and negatives and len(pairs)==len(negatives)
                        and all(len(p[1])==1 for p in pairs) and all(_integer(r.get('金額')) is not None for r in cover+later)
                        and sum(_integer(r['金額']) for r in cover)==net
                        and sum(_integer(r['金額']) for r in later)==net):
                    body=[d for d in later if not any(d is p[1][0] for p in pairs)]
                    if body and all(_integer(d['金額'])>=0 for d in body) and sum(_integer(d['金額']) for d in body)==amount:
                        details=body;values=[_integer(d['金額']) for d in body]
                        repeated_discounts=negatives
            # A complete page with the same total alone cannot prove that a
            # cover row is its aggregate. Native section evidence is reconciled
            # separately; ambiguous broad classifications stay for review.
            aggregate=(allow_aggregate_removal and not shared and _integer(row.get('数量'))==1 and str(row.get('単位') or '')=='式'
                       and details and all(v is not None for v in values) and sum(values)==amount)
            if aggregate:
                # The original cover summary is already retained in summaries.
                output.remove(row)
                for duplicate in repeated_discounts:
                    if duplicate in output:output.remove(duplicate)
            elif _integer(row.get('数量'))==1 and str(row.get('単位') or '')=='式':
                if row.get('単価') in (None,''):
                    row['単価']=amount
                    row['__normalization']='原本の数量1式・金額を単価へ転記'
                row['__summary_only']=True
        adjustment=next((_integer(summary[k]) for k in ('端数調整','値引き','値引','出精値引き') if summary.get(k) is not None),None)
        before=_integer(summary.get('小計'));after=_integer(summary.get('改小計'))
        discount_evidence=adjustment is not None and (_printed_discount(summary,adjustment) or any(
            _integer(r.get('金額'))==adjustment and _printed_discount(r,adjustment) for r in cover))
        if (adjustment is None or adjustment>=0 or before is None or after is None
                or before+adjustment!=after or not discount_evidence):continue
        discounts=[r for r in output if r.get('__source_name')==source_name and _integer(r.get('__page_number'))==page
                   and re.search('値引|調整|出精',str(r.get('品名') or '')) and _integer(r.get('金額'))==adjustment
                   and r.get('抽出元テキスト範囲')]
        for row in discounts:
            # A monetary discount is a ledger adjustment, not an invented work
            # quantity. Preserve every quantity/unit actually printed by source.
            if row.get('数量') is None and row.get('単位') in (None,''):
                row.update(数量=1,単位='式')
                row['__normalization']='原本の値引き金額を1件の金額調整として保持'
            if _integer(row.get('数量'))==1 and row.get('単位')=='式' and row.get('単価') is None:
                row['単価']=adjustment
            row['__summary_only']=True
        if discounts:continue
        scoped=[r for r in output if r.get('__source_name')==source_name
                and page<=(_integer(r.get('__page_number')) or 0)
                and (next_cover is None or (_integer(r.get('__page_number')) or 0)<next_cover)]
        values=[_integer(r.get('金額')) for r in scoped]
        if not scoped or any(v is None for v in values) or sum(values)!=before:continue
        if any(re.search('値引|調整|出精',str(r.get('品名') or '')) and _integer(r.get('金額'))==adjustment for r in scoped):continue
        vendors=list(dict.fromkeys(str(r.get('見積元') or '') for r in scoped if r.get('見積元')))
        vendor=summary.get('見積元') or (vendors[0] if len(vendors)==1 else None)
        output.append({'品名':'値引き','仕様':'原本に記載された値引き','数量':1,'単位':'式',
                       '単価':adjustment,'金額':adjustment,'見積元':vendor,'工事種別':'諸経費',
                       '__source_name':source_name,'__page_number':page,'__summary_only':True,
                       '抽出元テキスト範囲':summary.get('抽出元テキスト範囲')})
    return output


def reconcile_native_cover_sections(records, summaries, source_name, data, *, diagnostics=None, recover_cover_amounts=False):
    """Remove only native-proved aggregates; retain every actual fee/detail."""
    from source_table import read_native_cover_groups
    if diagnostics is None:
        proofs = read_native_cover_groups(data, source_name, records, summaries, recover_cover_amounts=recover_cover_amounts)
    else:
        result = read_native_cover_groups(data, source_name, records, summaries, explain=True,
                                          recover_cover_amounts=recover_cover_amounts)
        proofs = result['proofs']
        diagnostics.extend(result['diagnostics'])
    output = [dict(r) for r in records]
    removed = set()
    recovered = []
    summaries = [dict(s) for s in summaries]
    for proof in proofs:
        # Worker results cross a pickle boundary. Whole-dict equality is not
        # row identity: an unrelated NaN field compares unequal after transfer.
        # Positions refer to this exact input and do not weaken physical proof.
        removed.update(proof['removed_indices'])
        recovered.extend(proof['recovered_rows'])
        for section in proof['sections']:
            for index in section['row_indices']:
                row = output[index]
                if not str(row.get('部位') or '').strip():
                    row['部位'] = section['label']
                if not str(row.get('工事種別') or '').strip():
                    row['工事種別'] = section['label']
        for evidence in proof.get('amount_only_rows', []):
            row = output[evidence['index']]
            row.update(数量=None, 単位=None, 単価=None)
            if str(row.get('工事種別') or '').strip() in ('', '未分類'):
                row['工事種別'] = '諸経費'
            row['__native_amount_line'] = {k:v for k,v in evidence.items() if k != 'index'}
            row['__summary_only'] = True
    if proofs:
        native_sha = proofs[0]['source_sha256']
        summaries = [summary for summary in summaries if not (summary.get('__source_name') == source_name
            and summary.get('原本合計根拠', {}).get('source_sha256') == native_sha)]
        # Original-page values are separate evidence, never a repair of OCR.
        # Preserve the supplied reading under its own key and do not let its
        # uncertain money override a completely proved physical document.
        financial = ('小計','改小計','税抜合計','消費税','工事費計','税込合計','端数調整')
        from estimate_pipeline import SUMMARY_ITEM_KEYS
        from source_subtotal_checks import covered_by_verified_work_subtotal
        original_subtotals = [check for proof in proofs for check in proof['checks']]
        for summary in summaries:
            if summary.get('__source_name') != source_name:
                continue
            if '__ocr_summary_original' not in summary:
                summary['__ocr_summary_original'] = dict(summary)
            for key in (*financial, *SUMMARY_ITEM_KEYS):
                summary.pop(key, None)
            summary.pop('__page_role', None)
            if isinstance(summary.get('__subtotal_checks'), list):
                summary['__subtotal_checks'] = [
                    check for check in summary['__subtotal_checks']
                    if not covered_by_verified_work_subtotal(check, original_subtotals)
                ]
        native_summaries = []
        for proof in proofs:
            totals = proof['original_totals']
            native_summaries.append(dict(__source_name=source_name,
                __page_number=proof['cover_page'], __page_role='cover_summary_page',
                改小計=totals['net'], 消費税=totals['tax'], 工事費計=totals['gross'],
                工事項目=[dict(工事項目=row['name'],金額=row['amount']) for row in proof['original_ledger']],
                表紙集計照合=proof['groups'], __subtotal_checks=proof['checks'],
                原本合計根拠=dict(page=proof['cover_page'],source_sha256=proof['source_sha256'],
                    net=totals['net'],tax=totals['tax'],gross=totals['gross'],
                    evidence=[totals[k+'_evidence'] for k in ('net','tax','gross')]),
                OCR要約の照合=proof['ocr_checks']))
        summaries = native_summaries + summaries
    return [row for index, row in enumerate(output) if index not in removed] + recovered, summaries
