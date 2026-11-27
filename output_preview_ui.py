from guide_theme import line as guide_text
"""Review the actual template pages before consenting to final PDF output."""
from estimate_review import build_preview, estimate_for_output
from conversation_assistant import print_rows


def page_controls(st, rows, metadata):
    printed = print_rows(rows)
    labels = {r['row_id']: f"No.{r['no']} {r['trade']}／{r['name']}" for r in printed}
    options = list(labels)
    if st.session_state.pop('_review_reset_pages', False):
        st.session_state['review_page_breaks'] = []
        st.session_state.pop('_review_requested_pages', None)
        st.session_state.pop('_review_preview', None)
    # A row excluded since the previous preview is no longer a page boundary.
    current = st.session_state.get('review_page_breaks', [])
    if any(k not in options for k in current):
        st.session_state['review_page_breaks'] = [k for k in current if k in options]
        st.session_state['_review_requested_pages'] = {k: v for k, v in st.session_state.get('_review_requested_pages', {}).items() if k in options}
    def manual_change():
        st.session_state.pop('_review_requested_pages', None)
    with st.expander('ページの区切りを変える（必要なときだけ）'):
        st.caption('通常は工種ごとに分けます。2行以下の小さな工種は他の明細と同じページにします。一式まとめでは工種を別々に載せます。')
        selected = st.multiselect('ここから新しいページにする品目', options,
            format_func=lambda k: labels[k], key='review_page_breaks', on_change=manual_change)
        st.caption('区切りを指定した場合は、その位置を優先します。1ページ20行に収まらない場合は追加で改ページします。「足場工事から4ページ目にして」と声で相談することもできます。')
        if st.button('自動で見やすく分け直す', key='review_auto_pages'):
            st.session_state['_review_reset_pages'] = True
            st.rerun()
    metadata['改ページ'] = selected
    metadata['希望ページ'] = st.session_state.get('_review_requested_pages', {})
    return metadata


def render_preview(st, draft, valid, *, provisional=False, beginner=False, markup_entered=True):
    from character_guide import enabled, phase, action_button, jump
    from workflow_steps_ui import render_step_heading
    render_step_heading(st, 4)
    st.caption('お客様に渡す前に、名前・金額・内容を確認できます。' if beginner
               else 'まだ確定しません。表紙から最後の明細まで確認できます。')
    if provisional:
        st.info('仮見積（社内確認用）です。この画面で見るだけで、提出用には保存できません。')
    elif draft['unresolved'] and valid:
        st.info('重複の可能性がある品目を含む確認用です。仕上がりは先に見られます。提出用の確定前に、上の重複確認で採用する内容を決めてください。')
    before = st.session_state.get('_review_preview')
    already_ready = bool(before and before['fingerprint'] == draft['fingerprint'] and valid)
    title = draft['payload']['表題']
    missing_names = [label for key,label in [('宛名','お客様名'),('工事名称','工事名')] if not str(title.get(key,'')).strip()]
    if enabled(st) and not already_ready:
        total = draft['payload']['合計']['税込売価']
        if provisional:
            phase(st, '社内仮見積の金額を確認する', f'社内確認用の仮見積は税込{total:,}円です。原本の差額が未確定なので、提出用PDFは作れません。')
        elif missing_names:
            phase(st, '名前と上乗せ額を入力する', '上乗せ額と' + '・'.join(missing_names) + 'を入力しましょう。金額は「10万円乗せて」とも伝えられます。')
        elif not valid:
            phase(st, '金額を確認する', '確認が必要な項目が残っています。下の入力欄と検算を確認しましょう。')
        elif not markup_entered:
            phase(st, '上乗せ額を入力する', guide_text('markup') + ' 上乗せなしなら、0円のまま次に進めます。')
        else:
            phase(st, '最終金額を確認する', guide_text('preview', total=total))
    label = ('仮見積を見る（社内確認用）' if provisional else
             'この金額で次へ' if beginner else '完成イメージを見る')
    clicked = False
    if not (beginner and already_ready):
        if not beginner:
            st.caption('今やること：下のボタンで、見積書の仕上がりを確認します。')
        preview_action = st.empty() if beginner else st
        if enabled(st) and missing_names:
            jump(st, '名前と上乗せ額の入力欄へ', '#guide-price-inputs')
        elif enabled(st):
            clicked = action_button(st, label, key='review_preview', disabled=not valid, type='primary', width='stretch')
        else:
            clicked = preview_action.button(label, key='review_preview', disabled=not valid, type='primary', width='stretch' if beginner else 'content')
    if clicked:
        st.session_state.pop('_guide_reply', None)
        st.session_state.pop('_review_preview', None)
        try:
            from pour_layout import describe
            from pdf_worker import render_pages
            with st.spinner('ページの完成イメージを作っています…'):
                result = build_preview(draft)
                if not result.ok:
                    raise ValueError(' / '.join(result.errors))
                pages = describe(estimate_for_output(draft))
                images=render_pages(result.pdf_data, stamp='仮見積・社内確認用') if provisional else render_pages(result.pdf_data)
                if len(images) != len(pages):raise ValueError('ページ数を確認できません。')
                st.session_state['_review_preview'] = {'fingerprint': draft['fingerprint'], 'images': images, 'pages': pages}
                from work_effects import cue
                cue(st, 'preview')
                if beginner:
                    preview_action.empty()
        except (ValueError, OSError) as exc:
            st.error('完成イメージを作れませんでした。' + str(exc))
    preview = st.session_state.get('_review_preview')
    ready = bool(preview and preview['fingerprint'] == draft['fingerprint'] and valid)
    if ready:
        if provisional and enabled(st):
            phase(st, '社内仮見積を確認する', '社内確認用の仮見積です。業者に確認するまでは、提出用PDFは作れません。')
            jump(st, '原本と差額に戻る', '#cyca-step-2')
        pages = preview['pages']
        st.success(f"全{len(pages)}ページです。施工業者名はお客様向け帳票に載せません。")
        index = st.selectbox('見たいページを選ぶ', range(len(pages)),
            format_func=lambda i: f"{pages[i]['page']}ページ目：{pages[i]['label']}",
            key='review_preview_page_' + draft['fingerprint'])
        details = pages[index]['rows']
        if details:
            st.caption(f"No.{details[0]['no']}〜No.{details[-1]['no']}（{len(details)}品目）")
        st.image(preview['images'][index], width='stretch')
        if details:
            with st.expander('このページの品目を確認する'):
                for row in details:
                    st.write(f"No.{row['no']} {row['name']}")
        st.info('直したいときは、上に戻って入力を変えてください。' if beginner
                else '直したい場合は、上の「ページの区切りを変える」か音声相談を使い、完成イメージをもう一度確認してください。')
        if not provisional and not beginner:
            st.write('このページ分けでPDFを作成してよいですか？')
            st.caption('よければ、下の「内容とページ分けは、これでOKです」にチェックし、「この内容で見積書を作成」を押してください。')
    elif preview:
        st.info(f'内容が変わりました。「{label}」を押して、最新の内容を確認してください。')
    return ready
