"""Original, items, totals, then the human check in a stable reading order."""
from pathlib import Path
from decimal import Decimal, ROUND_HALF_UP
from html import escape
from collections import OrderedDict
import copy
import math
import re
import unicodedata
from source_amounts import read_amounts, net_from_gross

_PREVIEW_CACHE_MAX_PAGES = 64
_PREVIEW_CACHE_MAX_BYTES = 64 * 1024 * 1024


def _trim_preview_cache(cache):
    # A previous session may still contain the former plain-dict cache.
    # Oversized single images must never evict all the useful small originals.
    for key in list(cache):
        if len(cache[key]) > _PREVIEW_CACHE_MAX_BYTES:
            del cache[key]
    size = sum(len(data) for data in cache.values())
    while cache and (len(cache) > _PREVIEW_CACHE_MAX_PAGES or size > _PREVIEW_CACHE_MAX_BYTES):
        _, old = cache.popitem(last=False)
        size -= len(old)


def _turn_page(state, key, change, pages):
    state[key] = max(1, min(pages, state.get(key, 1) + change))


def _preview_body(st, source, store, *, default_page=1, large=False):
    pages = max(1, int(source.get('pages', 1)))
    page_key = ('review_source_large_page_' if large else 'review_source_page_') + source['id']
    if page_key not in st.session_state:
        st.session_state[page_key] = max(1, min(default_page, pages))
    page = max(1, min(pages, st.session_state[page_key]))
    data = _preview_data(st, source, store, page)
    if pages > 1:
        nav=('source_large_navigation_' if large else 'source_navigation_')+source['id']
        st.html(f'<style>.st-key-{nav} [data-testid="stHorizontalBlock"]{{flex-wrap:nowrap!important}}'
                f'.st-key-{nav} [data-testid="stColumn"]{{min-width:0!important;flex:1 1 0!important}}'
                f'.st-key-{nav} p{{font-size:13px;text-align:center}}</style>')
        with st.container(key=nav):
            previous, position, following = st.columns([1, 1.2, 1],vertical_alignment='center',gap='small')
            previous.button('← 前へ', key=page_key+'_previous', disabled=page == 1, on_click=_turn_page,
                            args=(st.session_state, page_key, -1, pages), width='stretch')
            position.markdown(f'**{page}ページ目 / 全{pages}ページ**')
            following.button('次へ →', key=page_key+'_next', disabled=page == pages, on_click=_turn_page,
                             args=(st.session_state, page_key, 1, pages), width='stretch')
    else:
        st.caption('1ページ目 / 全1ページ')
    if data is not None:
        # Changing this container's identity also replaces the old image node,
        # so a new page number cannot briefly label the previous bitmap.
        with st.container(key=('source_large_image_' if large else 'source_image_')+source['id']+'_'+str(page)):
            st.image(data, width='stretch')
    else:
        st.info('原本を表示できませんでした。元のファイルを開いて確認してください。')


def _preview_data(st, source, store, page):
    key = (source['id'], page, 'large-v2')
    cache = st.session_state.setdefault('_review_source_previews', {})
    if not isinstance(cache, OrderedDict):
        cache = OrderedDict(cache)
        st.session_state['_review_source_previews'] = cache
    _trim_preview_cache(cache)
    try:
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
        from pdf_worker import render_original
        suffix = Path(source['name']).suffix.lower().lstrip('.')
        data = render_original(store.read(source['id']), suffix, page)
        if len(data) <= _PREVIEW_CACHE_MAX_BYTES:
            cache[key] = data
            _trim_preview_cache(cache)
        return data
    except (ValueError, RuntimeError, OSError, IndexError):
        return None


def preview(st, source, store, *, default_page=1, large=False):
    # Page turns update this fragment only, keeping the surrounding form intact.
    fragment = getattr(st, 'fragment', lambda function: function)
    return fragment(_preview_body)(st, source, store, default_page=default_page, large=large)


def _large_preview(st, source, store):
    """An explicit enlarging action, without leaving the verification form."""
    @st.dialog('元の見積書を大きく確認', width='large')
    def show():
        if not st.session_state.get('_guide_enabled'):
            st.caption(source['name'])
        page = st.session_state.get('review_source_page_' + source['id'], 1)
        preview(st, source, store, default_page=page, large=True)
    show()


def source_title(source, metadata, source_count):
    names = list(dict.fromkeys(str(item.get('工事名称') or '').strip()
                  for item in metadata.get('summary_sources', [])
                  if item.get('元ファイル') == source['name'] and str(item.get('工事名称') or '').strip()))
    if len(names) == 1:
        return names[0]
    if len(names)>1:
        return ' ／ '.join(names)+f'（{len(names)}件）'
    if not names and source_count == 1:
        return str(metadata.get('工事名称') or '').strip()
    return ''


def source_vendor(source, metadata, rows):
    candidates=[str(r.get('見積元') or '').strip() for r in rows if r.get('原本ID')==source['id']]
    candidates += [str(s.get('見積元') or '').strip() for s in metadata.get('summary_sources',[])
                   if s.get('元ファイル')==source['name']]
    # Extraction can use the original filename when no issuer was found.
    # Ignore only that placeholder; distinct issuer candidates still conflict.
    filename_key = ''.join(unicodedata.normalize('NFKC', str(source.get('name') or '')).split())
    known=list(dict.fromkeys(v for v in candidates
               if v and v.lower() not in ('不明','unknown','不明な会社','none','nan')
               and ''.join(unicodedata.normalize('NFKC', v).split()) != filename_key))
    return known[0] if len(known)==1 else ('業者名を確認' if known else '業者名の記載なし')


def _number(value):
    try:
        value = Decimal(str(value))
        if not value.is_finite(): return '要確認'
        return f'{value:,.0f}' if value == value.to_integral_value() else f'{value:,f}'.rstrip('0').rstrip('.')
    except Exception:
        return '要確認'


def _items_html(rows):
    table = []
    for number, row in enumerate(rows, 1):
        name = escape(str(row.get('品名') or '品名を確認してください'))
        part = str(row.get('部位') or '')
        context = part if part and part != str(row.get('工事種別') or '') else ''
        spec = escape(' ｜ '.join(v for v in (context, str(row.get('仕様') or '')) if v))
        original_note = str(row.get('備考') or '').strip()
        note_html = f'<small>原本の注記：{escape(original_note)}</small>' if original_note else ''
        amount_only = bool(row.get('原本金額行の根拠'))
        if amount_only and row.get('原本照合の表示補足'):
            note_html += '<small>' + escape(str(row['原本照合の表示補足'])) + '</small>'
        quantity = '記載なし' if amount_only else escape(_number(row.get('数量')) + ' ' + str(row.get('単位') or ''))
        price = '記載なし' if amount_only else escape(_number(row.get('原価単価'))) + '円'
        table.append(f'<tr><td class="item-name"><b>{number}. {name}</b><small>{spec}</small>{note_html}</td>'
                     f'<td data-label="数量">{quantity}</td>'
                     f'<td data-label="単価">{price}</td>'
                     f'<td data-label="金額">{escape(_number(row.get("原価金額")))}円</td></tr>')
    return ('<style>.cyca-source-list{container-type:inline-size}'
            '.cyca-source-items{width:100%;border-collapse:collapse;font-size:16px;table-layout:fixed}'
            '.cyca-source-items th,.cyca-source-items td{padding:13px 8px;border-bottom:1px solid #d9e4eb;text-align:right;vertical-align:top}'
            '.cyca-source-items th:first-child,.cyca-source-items td:first-child{text-align:left;width:43%;overflow-wrap:anywhere}'
            '.cyca-source-items th:nth-child(2){width:13%}'
            '.cyca-source-items th:nth-child(3),.cyca-source-items th:nth-child(4){width:22%}'
            '.cyca-source-items td:not(:first-child){white-space:nowrap;font-variant-numeric:tabular-nums}'
            '.cyca-source-items small{display:block;font-size:14px;line-height:1.6;color:#4d6373;margin-top:5px;font-weight:400}'
            '@container(max-width:680px){.cyca-source-items,.cyca-source-items tbody{display:block}'
            '.cyca-source-items thead{display:none}.cyca-source-items tr{display:grid;grid-template-columns:1fr 1.2fr 1.3fr;gap:8px 12px;padding:16px 0;border-bottom:1px solid #d9e4eb}'
            '.cyca-source-items td{border:0;padding:0;font-size:15px;min-width:0}'
            '.cyca-source-items td:first-child{width:auto;grid-column:1/-1;font-size:16px}'
            '.cyca-source-items td[data-label]::before{content:attr(data-label);display:block;font-size:12px;color:#4d6373;margin-bottom:3px}'
            '.cyca-source-items td:nth-child(2){text-align:left}}'
            '@container(max-width:360px){.cyca-source-items tr{grid-template-columns:1fr 1fr}'
            '.cyca-source-items td:last-child{grid-column:1/-1;font-weight:600}}</style>'
            '<div class="cyca-source-list"><table class="cyca-source-items" aria-label="読み取った品目の一覧"><thead><tr><th>品目・仕様</th><th>数量</th><th>単価</th><th>金額</th></tr></thead><tbody>'
            + ''.join(table) + '</tbody></table></div>')


def _show_spec_original(state, sid, page):
    state['review_source_page_' + sid] = page


def _render_spec_comparisons(st, rows, sid):
    current = {row.get('行ID'): row for row in rows}
    positions = {row.get('行ID'): number for number, row in enumerate(rows, 1)}
    for finding in st.session_state.get('_review_spec_history', {}).get('findings', []):
        row = current.get(finding.get('行ID'))
        if row is None or finding.get('原本ID') != sid:
            continue
        page = finding['ページ']
        with st.expander(f"{positions[finding['行ID']]}番の品目：仕様の表記を見比べる", expanded=False):
            st.write(f'以前の読み取りと仕様の表記が違います。原本の{page}ページと見比べてください。')
            # Original text may contain Markdown links/images. Never interpret
            # it or fetch external resources while comparing private readings.
            st.text('品目：' + row['品名'])
            st.text('今回：' + finding['今回の仕様'])
            for candidate in finding['過去の表記']:
                st.text('以前：' + candidate['仕様'])
            if row.get('仕様') != finding['今回の仕様']:
                st.text('訂正後：' + str(row.get('仕様') or ''))
            st.caption('以前の表記も正解とは限りません。直す場合は「品目の読み取りが違うときだけ直す」で、原本を見て訂正理由も残してください。')
            st.button(f'原本の{page}ページを見る', key='review_spec_original_' + sid + '_' + finding['行ID'],
                      on_click=_show_spec_original, args=(st.session_state, sid, page))


def _source_exception_card(st, rows, source):
    """Show mismatches and a narrow, explicit row action before the long list."""
    from item_correction_ui import apply_inclusion
    if not rows:
        return
    selected = [r for r in rows if r.get('採用', True)]
    try:
        actual = sum((Decimal(str(r['原価金額'])) for r in selected), Decimal(0))
        if not actual.is_finite(): actual = None
    except (ValueError, TypeError, KeyError, ArithmeticError):
        actual = None
    net = st.session_state.get('review_net_' + source['id'], source.get('net_total'))
    mismatch = actual is not None and net is not None and actual != net
    excluded = [r for r in rows if not r.get('採用', True)]
    if not mismatch and not excluded:
        return
    with st.container(border=True):
        if mismatch:
            st.markdown(f'**先に品目を確認してください。品目の合計 {actual:,.0f}円 ／ 原本 {net:,}円 ／ 差 {abs(actual-net):,.0f}円。**')
            if actual < net:
                st.write('表紙の諸経費・法定福利費・端数調整や、品目が抜けていないか原本で確認してください。')
            else:
                st.write('表紙の集計を明細にも数えていないか、原本のページを見比べてください。本物の工事・諸経費は残します。')
            notices = {
                'record_page_unverified': '品目の原本ページ',
                'record_amount_unverified': '品目の金額',
                'physical_cover_totals_unverified': '原本に明記された税抜・消費税・税込の合計',
                'physical_cover_ledger_incomplete': '表紙に印字された全ての金額行',
                'physical_document_scope_unverified': '原本全ページと品目の対応',
                **{'ocr_'+field+'_'+state: label for field,label in
                   (('page','読み取り結果の表紙ページ'),('net','読み取り結果の税抜合計'),
                    ('tax','読み取り結果の消費税'),('gross','読み取り結果の税込合計'))
                   for state in ('missing','invalid','conflict')},
                'ocr_totals_incoherent': '読み取り結果の税抜・消費税・税込の計算',
                'cover_classification_missing': '表紙の区分',
                'cover_page_or_totals_unverified': '表紙のページと税抜・消費税・税込の対応',
                'cover_page_ambiguous': '表紙と集計のページ対応',
                'cover_ledger_incomplete': '表紙の全項目と合計の対応',
                'cover_rows_not_printed': '表紙の品目名と金額の記載',
                'cover_totals_not_printed': '表紙に印字された合計',
                'cover_sections_ambiguous': '表紙の工事区分と明細の対応',
                'detail_evidence_incomplete': '明細の全行・区分・小計との対応',
                'section_totals_mismatch': '工事区分ごとの明細合計',
                'original_verification_unavailable': '原本ファイルとの照合',
            }
            pending = list(dict.fromkeys(notices.get(item.get('reason'), '原本と明細の対応')
                for item in source.get('aggregate_check_diagnostics', [])
                if item.get('status') != 'matched'))
            if pending:
                st.caption('自動で確認できなかった点：' + '、'.join(pending) + '。原本を見比べて確認してください。')
        for row in excluded:
            st.caption(f"計算から外した品目：{row['品名']} ／ {row.get('除外理由', '')}")
        options = {r['行ID']: r for r in rows}
        sid = source['id']
        chosen = st.selectbox('確認する品目', list(options),
            format_func=lambda k: f"{options[k].get('ページ', '?')}ページ：{options[k]['品名']} ／ {_number(options[k].get('原価金額'))}円",
            key='review_exception_row_' + sid)
        row = options[chosen]
        st.write(f"確認する行：{row['品名']} ／ {_number(row.get('原価金額'))}円")
        choice = st.radio('この行をどう扱いますか？', ['見積に含める', '表紙の集計なので明細には含めない'],
                          key='review_exception_choice_' + sid + '_' + chosen)
        reason = st.text_input('原本で確認した内容（必須）', key='review_exception_reason_' + sid + '_' + chosen,
                               placeholder='例：1ページの作業Aは2ページの内訳をまとめた集計です')
        if not str(reason).strip():
            st.caption('原本で行の役割を確認し、上の欄に理由を入れると反映できます。金額だけで判断しないでください。')
        st.button('この行の扱いを反映する', key='review_exception_apply_' + sid,
                  disabled=not str(reason).strip(), on_click=apply_inclusion,
                  args=(st.session_state, rows, chosen, choice == '見積に含める', reason))
        st.caption('数量や金額の読み取り違いは、下の「1品ずつ入力して直す」で訂正できます。')


def _render_items(st, rows, sid):
    included = [r for r in rows if r.get('採用', True)]
    st.subheader(f'② 読み取った品目（{len(included)}件）',anchor=False)
    table_slot = st.container()
    with st.expander('品目の読み取りが違うときだけ直す'):
        import pandas as pd
        from estimate_review import clean
        st.caption('原本を見ながら直してください。訂正理由も残します。合計に合わせるための架空の品目は追加できません。')
        columns = ['品名','仕様','備考','数量','単位','原価単価','原価金額','訂正理由','行ID']
        frame = pd.DataFrame(rows).reindex(columns=columns)
        # Missing optional text initially becomes float/NaN in pandas. After
        # clean() writes it as an empty string, Streamlit sees a different
        # editor schema and discards the user's first edit. Canonical dtypes
        # must be set before registering both editors, including all-empty data.
        for field in ('品名','仕様','備考','単位','訂正理由','行ID'):
            frame[field] = pd.Series([str(clean(value)) for value in frame[field]], dtype='string')
        config = {'行ID':None, '原価単価':st.column_config.NumberColumn('仕入単価', format='localized'),
                  '原価金額':st.column_config.NumberColumn('仕入金額', format='localized'),
                  '備考':'原本の注記（社内確認用）','訂正理由':'直した理由'}
        for field in ('数量','原価単価','原価金額'):
            try:
                values = [None if clean(value)=='' else value for value in frame[field]]
                frame[field] = pd.to_numeric(pd.Series(values),errors='raise').astype('Float64')
            except (ValueError, TypeError):
                # Preserve an unreadable original value instead of making it 0.
                config.pop(field,None)
        edited = st.data_editor(frame, hide_index=True, num_rows='fixed',
            key='review_source_items_'+sid+'_'+str(st.session_state.get('_review_editor_epoch',0)), width='stretch',
            disabled=['行ID'], column_config=config)
        by_id = {r['行ID']:dict(r) for r in rows}
        for change in edited.to_dict('records'):
            by_id[change['行ID']].update({k:clean(v) for k,v in change.items()})
        updated = list(by_id.values())
        with st.expander('詳しい設定（必要なときだけ）'):
            st.caption('「単価固定」は仕入単価のままにする品目だけ選びます。その行には利益を配分しません。')
            advanced_columns = ['品名','工事種別','部位','ページ','見積元','顧客備考','集計のみ','単価固定','採用','除外理由','行ID']
            advanced_frame = pd.DataFrame(updated).reindex(columns=advanced_columns)
            for field in ('品名','工事種別','部位','見積元','顧客備考','除外理由','行ID'):
                advanced_frame[field] = pd.Series([str(clean(value)) for value in advanced_frame[field]], dtype='string')
            try:
                advanced_frame['ページ'] = pd.to_numeric(pd.Series(
                    [None if clean(value)=='' else value for value in advanced_frame['ページ']]), errors='raise').astype('Float64')
            except (ValueError, TypeError):
                pass  # Keep an unreadable source page as evidence, never guess it.
            for field, default in [('集計のみ',False),('単価固定',False),('採用',True)]:
                advanced_frame[field] = pd.Series([default if clean(value)=='' else bool(value)
                                                   for value in advanced_frame[field]],dtype='boolean')
            advanced = st.data_editor(advanced_frame, hide_index=True, num_rows='fixed',
                key='review_source_advanced_'+sid+'_'+str(st.session_state.get('_review_editor_epoch',0)), width='stretch',
                disabled=['行ID','品名'], column_config={'行ID':None,'工事種別':'工事の種類','部位':'施工場所・部位',
                    'ページ':'原本のページ','見積元':'見積書の業者名','顧客備考':'お客様向け備考',
                    '集計のみ':st.column_config.CheckboxColumn('一式まとめに載せる費用'),
                    '採用':st.column_config.CheckboxColumn('見積に含める'),'除外理由':'含めない理由'})
            for change in advanced.to_dict('records'):
                by_id[change['行ID']].update({k:clean(v) for k,v in change.items() if k != '品名'})
            updated = list(by_id.values())
        from item_correction_ui import render_item_correction
        if not st.session_state.get('_review_quick_correction_' + sid):
            render_item_correction(st, updated, sid)
    with table_slot:
        st.html(_items_html([r for r in updated if r.get('採用', True)]))
        _render_spec_comparisons(st, updated, sid)
    return updated


_REFERENCE_REASON = '金額のない参考資料として、見積金額から除外'


def _apply_reference_choice(st, sid, detail_rows, reference):
    previous_key = '_review_reference_applied_' + sid
    previous = bool(st.session_state.get(previous_key, False))
    if previous == reference:
        return detail_rows
    updated = copy.deepcopy(detail_rows)
    selected = [r for r in updated if r.get('原本ID') == sid]
    saved_key = '_review_reference_previous_rows_' + sid
    if reference:
        st.session_state[saved_key] = {r['行ID']:{'採用':r.get('採用',True),'除外理由':r.get('除外理由','')} for r in selected}
        for row in selected:
            row.update(採用=False, 除外理由=_REFERENCE_REASON)
    else:
        saved = st.session_state.pop(saved_key, {})
        for row in selected:
            row.update(saved.get(row['行ID'], {'採用':True,'除外理由':''}))
    st.session_state[previous_key] = reference
    st.session_state['_review_assistant_rows'] = updated
    st.session_state['_review_editor_epoch'] = st.session_state.get('_review_editor_epoch', 0) + 1
    st.session_state['review_source_ok_' + sid] = False
    st.session_state.pop('_review_source_signature_' + sid, None)
    for key in ('_review_preview','_review_approval','_review_result','_vault_archive','_review_proposal'):
        st.session_state.pop(key, None)
    st.session_state['_review_export_ready'] = False
    return updated


def _render_reference_material(st, source, store, detail_rows):
    sid = source['id']
    st.info('見積書ではないと思われます。ご確認ください。')
    with st.expander('元の資料を見る'):
        if st.button('原本を大きく見る', key='review_enlarge_' + sid):
            _large_preview(st, source, store)
        preview(st, source, store)
    st.caption('図面や看板デザインなどは、見積金額に含めず原本を残せます。')
    reference = st.checkbox('参考資料として残す', key='review_reference_only_' + sid)
    detail_rows = _apply_reference_choice(st, sid, detail_rows, reference)
    source.update(tax_basis='税抜',tax_rate=.10,net_total=None,tax=None,gross_total=None,
                  reference_only=reference,reference_confirmed=reference,confirmed=reference)
    if st.button('見積書として読み直す', key='review_reparse_' + sid):
        st.session_state['_force_analyze'] = True
        st.session_state['_review_reparse_source'] = sid
        st.rerun()
    return detail_rows


def render_source(st, source, store, index, detail_rows=None):
    sid = source['id']
    readings = st.session_state.setdefault('_review_amount_readings', {})
    if sid not in readings:
        try:
            readings[sid] = read_amounts(source['name'], store.read(sid), st.session_state.get('_review_metadata', {}))
        except ValueError:
            readings[sid] = {'net_total':None,'tax':None,'gross_total':None,'tax_basis':'税抜','tax_rate':.10,'conflicts':[],'evidence':[],'page':1,'read_failed':True}
    reading = readings[sid]
    source['amount_reading'] = reading
    source['printed_subtotal_checks'] = copy.deepcopy(reading.get('subtotal_checks', []))
    source.pop('source_variance_decision', None)
    source.pop('source_subtotal_manual_decision', None)
    source['source_notes'] = reading.get('source_notes',[])
    defaults = st.session_state.setdefault('_review_amount_defaults', {})
    names = {'tax_basis':'review_basis_', 'tax_rate':'review_tax_', 'net_total':'review_net_', 'tax':'review_tax_amount_', 'gross_total':'review_gross_'}
    if sid not in defaults:
        defaults[sid] = True
        keep = bool(st.session_state.get('review_source_ok_' + sid))
        for field, prefix in names.items():
            value = reading.get(field)
            if field == 'tax_rate': value = '10%'
            if field == 'tax_basis': value = '税抜'
            if not keep or prefix + sid not in st.session_state:
                st.session_state[prefix + sid] = value
        if not keep or 'review_tax_exists_' + sid not in st.session_state:
            st.session_state['review_tax_exists_' + sid] = reading['tax'] is not None or reading['gross_total'] is not None
    title = source_title(source, st.session_state.get('_review_metadata', {}), len(st.session_state.get('_review_sources', [source])))
    source['project_name'] = title
    vendor = source_vendor(source, st.session_state.get('_review_metadata', {}), detail_rows or [])
    source['vendor_name'] = vendor
    from estimate_review import reference_material_allowed
    originals = st.session_state.get('_review_original_rows', detail_rows or [])
    reference_candidate = (detail_rows is not None and reference_material_allowed(originals, source)
                           and reference_material_allowed(detail_rows, source))
    heading = (f"{index}. {title or ('参考資料' if st.session_state.get('_guide_enabled') else source['name'])}" if reference_candidate else
               f"{index}. {vendor} ｜ {title or '工事名なし（無題）'}")
    st.html(f'<div id="cyca-source-{sid}" style="scroll-margin-top:5rem"></div>')
    # Do not auto-collapse a confirmed source: that used to move the page.
    with st.expander(heading, expanded=True):
        if not st.session_state.get('_guide_enabled'):
            st.caption('元ファイル：' + source['name'])
        if source.get('duplicate_count', 1) > 1:
            st.info(f"同じ原本が{source['duplicate_count']}回選ばれています。内容は1件として表示しています。")
        rows = [r for r in (detail_rows or []) if r.get('原本ID') == sid]
        if reference_candidate:
            return _render_reference_material(st, source, store, detail_rows)
        if detail_rows is not None and not rows:
            source.update(reference_only=False, reference_confirmed=False, confirmed=False)
            st.warning('品目を読み取れませんでした。品目・数量・単価のあるページを選び、もう一度読み取ってください。')
            st.session_state['review_source_ok_' + sid] = False
            st.checkbox('原本と品目・数量・金額が合っています',key='review_source_ok_'+sid,disabled=True)
            return detail_rows
        # Exceptions must precede the tall original preview, including when
        # responsive columns stack vertically on ordinary laptop widths.
        for item in source.get('aggregate_reconciliations', []):
            st.info(f"表紙の「{item['name']}」{item['amount']:,}円は、明細の区分・全行・小計と照合しました。二重には数えません。")
        if source.get('native_original_totals'):
            st.caption('合計は原本に印字された税抜・消費税・税込を、物理ページごとに照合しています。')
        if source.get('native_amount_line_proofs'):
            st.caption('金額だけの費用行は、原本に数量・単価の記載がないことを確認しています。値は補いません。')
            restored = [proof['name'] for proof in source['native_amount_line_proofs'] if proof.get('recovered_from_original')]
            if restored:
                st.info('読み取りから抜けていた「' + '」「'.join(restored) + '」を原本の表紙から追加しました。原本と見比べてください。')
        _source_exception_card(st, rows, source)
        evidence_slot = st.container()
        compare = 'source_compare_' + sid
        original_pane = 'source_original_' + sid
        columns_css = f'.st-key-{compare} > [data-testid="stLayoutWrapper"] > [data-testid="stHorizontalBlock"]'
        st.html(f'<style>.st-key-{compare}{{container-type:inline-size;min-width:0}}'
                f'{columns_css}{{align-items:stretch}}'
                f'{columns_css} > [data-testid="stColumn"]{{min-width:0}}'
                f'@container(min-width:851px){{{columns_css} > [data-testid="stColumn"]:first-child{{position:sticky;top:3.5rem;align-self:flex-start}}}}'
                f'@container(max-width:850px){{{columns_css}{{flex-direction:column}}'
                f'{columns_css} > [data-testid="stColumn"]{{width:100%!important;flex:1 1 100%!important}}}}'
                '</style>')
        with st.container(key=compare):
            original, reading_column = st.columns([1,1.1],gap='large')
            with original:
                with st.container(key=original_pane):
                    st.subheader('① 元の見積書',anchor=False)
                    if st.button('原本を大きく見る', key='review_enlarge_' + sid):
                        _large_preview(st, source, store)
                    first_problem = next((c.get('page') for c in source['printed_subtotal_checks']
                        if c.get('status') in ('variance', 'unverified') and type(c.get('page')) is int), 1)
                    preview(st, source, store, default_page=first_problem)
            with reading_column:
                return _render_source_details(st, source, reading, rows, detail_rows, evidence_slot=evidence_slot)


def _render_source_details(st, source, reading, rows, detail_rows, *, evidence_slot=None):
    sid = source['id']
    from amount_only_lines import verified as amount_only_verified
    # A file with extracted priced rows cannot silently become a reference
    # attachment through old UI state or a restored source dictionary.
    source.update(reference_only=False, reference_confirmed=False)
    if any(review.get('status') != 'completed' for review in reading.get('annotation_reviews', [])):
        st.info('欄外の注記は自動確認が終わっていません。左の原本で工事の範囲・除外条件も見比べてから、下の確認にチェックしてください。')
    if evidence_slot is None:
        evidence_slot = st.container()
    if rows:
        from item_correction_ui import render_item_correction
        if any(any(r.get(k) in (None, '') for k in ('数量', '単位', '原価単価', '原価金額')) for r in rows if r.get('採用', True) and not amount_only_verified(r, source)):
            render_item_correction(st, rows, sid, expanded=True)
            st.session_state['_review_quick_correction_' + sid] = True
        else:
            st.session_state['_review_quick_correction_' + sid] = False
        rows = _render_items(st, rows, sid)
        changes = {r['行ID']:r for r in rows}
        detail_rows = [changes.get(r['行ID'], r) for r in detail_rows]
    from row_evidence_gate import render as render_row_evidence
    with evidence_slot:
        row_evidence_ready = render_row_evidence(st, rows, source)
    if source['source_notes']:
        conditions = list(dict.fromkeys(str(note) for note in source['source_notes']
            if re.search(r'除く|除外|別途|対象外|含まれない|含まない|含みません|含んでいません|入っておりません', str(note))))
        if conditions:
            st.info('原本に書かれている工事範囲・除外条件です。')
            for note in conditions:
                st.write(note)
        with st.expander('原本の備考・施工範囲を見る（社内用）'):
            st.caption('原本の条件です。お客様向け備考には自動では載せません。')
            for note in source['source_notes']:st.write(note)
    st.subheader('③ 合計金額',anchor=False)
    if reading.get('quote_sections'):
        st.info(f"このPDFには{len(reading['quote_sections'])}件の見積が入っています。各見積の金額を分けて保持し、下に合計を表示しています。")
        for section in reading['quote_sections']:
            st.write(f"{section['page']}ページ：{section['name'] or '無題'} ／ 工事金額 {section['net_total']:,}円（税抜）")
    if st.session_state.get('review_net_' + sid) is None:
        st.info('原本の最後にある合計だけ教えてください。')
        missing = st.number_input('原本の最後にある合計金額（円）', value=None, min_value=0, step=1, key='review_missing_gross_' + sid)
        if missing is not None:
            st.session_state['review_net_' + sid] = net_from_gross(missing)
            st.session_state['review_gross_' + sid] = missing
            st.session_state['review_tax_amount_' + sid] = missing - st.session_state['review_net_' + sid]
            st.session_state['review_tax_exists_' + sid] = True
            st.session_state['review_resolve_totals_' + sid] = True
    with st.expander('原本の合計と違うときだけ直す'):
        st.caption('普段は明細が税抜・消費税10%です。原本の記載に合わせるときだけ変更します。')
        source['tax_basis'] = st.selectbox('明細の金額の扱い', ['税抜', '税込', '非課税', '不明'], key='review_basis_' + sid)
        rate = st.selectbox('消費税率を変更', ['10%', '8%', '0%', '不明'], key='review_tax_' + sid)
        source['tax_rate'] = {'10%':.10,'8%':.08,'0%':0}.get(rate)
        source['net_total'] = st.number_input('工事金額（税抜・円）', min_value=0, value=None, step=1, key='review_net_' + sid, format='%d')
        check_tax = st.checkbox('原本に消費税と合計の記載がある', key='review_tax_exists_' + sid)
        tax = st.number_input('原本の消費税（円）', min_value=0, value=None, step=1, key='review_tax_amount_' + sid)
        gross = st.number_input('原本の合計金額（円）', min_value=0, value=None, step=1, key='review_gross_' + sid)
        source['tax'] = tax if check_tax else None
        source['gross_total'] = gross if check_tax else None
        if reading['conflicts']:
            st.checkbox('原本の最後の合計を見て、この金額に修正しました', key='review_resolve_totals_' + sid)
    net = source['net_total']
    calc_tax = int((Decimal(net) * Decimal(str(source['tax_rate'] or 0))).quantize(Decimal(1), rounding=ROUND_HALF_UP)) if net is not None else None
    show_tax = source['tax'] if source['tax'] is not None else calc_tax
    show_gross = source['gross_total'] if source['gross_total'] is not None else (net + show_tax if net is not None else None)
    # Full-width amounts do not truncate in a narrow Safari window.
    for label, value in zip(['工事金額（税抜）', '消費税', '合計（税込）'], [net, show_tax, show_gross]):
        st.markdown(f'**{label}　{value:,}円**' if value is not None else f'**{label}　未確認**')
    problems=[]
    if not row_evidence_ready:
        problems.append('仕様・注記を原本と照合した内容が未入力です。「仕様・注記の読み取りを見比べる」で確認してください。')
    if reading.get('read_failed'): problems.append('原本を読み取れませんでした。画像として保存した原本をもう一度読み込んでください。')
    if source.get('read_errors'): problems.append('読み取れていないページがあります。この見積をもう一度読み込んでください。')
    try:
        from estimate_review import integer,section_tax_matches
        actual = sum(integer(r['原価金額']) for r in rows if r.get('採用', True)) if rows else None
    except (ValueError, TypeError, OverflowError):
        actual = None
    if rows:
        bad=[]
        for number,row in enumerate(rows,1):
            if not row.get('採用', True):
                continue
            fields=[]
            amount_line = amount_only_verified(row, source)
            for field,label in [('数量','数量'),('原価単価','単価'),('原価金額','金額')]:
                if amount_line and field != '原価金額':
                    continue
                try:
                    if row.get(field) in ('',None) or not math.isfinite(float(row[field])): fields.append(label)
                except (ValueError,TypeError): fields.append(label)
            if fields: bad.append(f"{number}番目の{'・'.join(fields)}")
            if not str(row.get('品名') or '').strip(): bad.append(f'{number}番目の品名')
        if any(not r.get('ページ') for r in rows) and source.get('pages',1)>1:
            problems.append('品目の原本ページが分かりません。品目の修正欄でページを指定してください。')
        if bad: problems.append('未確認：'+'、'.join(bad)+'。上の「品目の読み取りが違うときだけ直す」で直せます。')
    from source_rounding import printed_rounding
    rounded=[r for r in rows if printed_rounding(r) is not None]
    source['rounding_rows']=[r['行ID'] for r in rounded]
    if rounded:
        st.info('原本の数量表示の丸めによる計算差がある品目です：'+
                '、'.join(str(rows.index(r)+1)+'番目' for r in rounded)+
                '。仕入金額は原本どおりに保持します。お客様向けは、同じ数量で単価と金額の計算が合うよう別に設定します。')
    if reading.get('amount_notes'):
        from source_variants import notes_message
        st.info('明細とは別の金額が書かれています：'+notes_message(reading['amount_notes'])+'。自動では差し引きません。')
        with st.expander('この金額をどう扱うか確認する'):
            st.caption('NET金額が税込か税抜か、値引きがどの金額に対するものかを原本・業者に確認してください。必要なら上の合計・品目を訂正し、根拠を残します。')
            source['amount_notes_resolution']=st.text_input('採用する金額と確認した内容',key='review_amount_notes_'+sid,
                placeholder='例：業者に確認済み。今回は明細記載の金額を採用する')
        if not str(source.get('amount_notes_resolution') or '').strip():
            problems.append('NET金額・税込後の値引きの扱いが未確認です。上の「この金額をどう扱うか確認する」を開いてください。')
    if net is None: problems.append('原本の合計金額を入力すると確認できます。')
    if net is not None and show_tax is not None and source['gross_total'] is not None and net+show_tax != source['gross_total']:
        problems.append('工事金額＋消費税が原本の合計と合いません。「原本の合計と違うときだけ直す」で確認してください。')
    if source['tax'] is not None and calc_tax is not None and abs(source['tax']-calc_tax)>1 and not section_tax_matches(source):
        problems.append(f'消費税が{rate}の計算と合いません。原本の金額を確認してください。')
    if reading['conflicts'] and not st.session_state.get('review_resolve_totals_' + sid):
        problems.append('原本に複数の合計があります。「原本の合計と違うときだけ直す」で最後の合計を確認してください。')
    if source['tax_basis'] not in ('税抜','非課税') or source['tax_rate'] is None:
        problems.append('通常と異なる見積です。原本の税の扱いを確認してください。')
    from source_subtotal_review_ui import render as render_subtotal
    if render_subtotal(st, source, rows, actual, other_blockers=bool(problems)):
        if any(c.get('status') == 'variance' for c in source['printed_subtotal_checks']):
            problems.append('原本の小計が未解決です。業者に確認するまでは、提出用の見積には進めません。')
        else:
            problems.append('原本の小計が未確認です。原本と読み取った内容を見比べてください。')
    elif actual is not None and net is not None and actual != net:
        problems.append(f'品目の合計と原本が{abs(actual-net):,}円違います。原本の値引き・諸経費や品目を確認し、上の修正欄で直してください。合計だけを合わせる変更はしません。')
        st.caption(f'品目の合計：{actual:,}円 ／ 原本の工事金額：{net:,}円')
    from estimate_review import digest
    signature = digest([source.get(k) for k in ('tax_basis','tax_rate','net_total','tax','gross_total','amount_notes_resolution','row_evidence_confirmation','source_subtotal_manual_decision')] + [rows])
    last = st.session_state.get('_review_source_signature_' + sid)
    if problems or (last is not None and last != signature):
        st.session_state['review_source_ok_' + sid] = False
    st.session_state['_review_source_signature_' + sid] = signature
    if problems:
        st.warning('まだ確認できない理由\n\n'+'\n\n'.join(dict.fromkeys(problems)))
    else:
        st.caption('原本と上の品目・数量・金額を見比べ、合っていればチェックしてください。')
    source['confirmed'] = st.checkbox('原本と品目・数量・金額が合っています', key='review_source_ok_' + sid, disabled=bool(problems)) and not problems
    return detail_rows
