"""Session-only, deterministic guide. No model, memory service, or outbound action."""
from base64 import b64encode
from contextlib import nullcontext
from decimal import Decimal, InvalidOperation
from html import escape
from pathlib import Path
import copy
import re
import threading
import unicodedata

from estimate_review import digest
from guide_theme import line as guide_text

_LOCAL = threading.local()
_AMOUNT = r'(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?'
_MARKUP = re.compile(r'(?:見積全体に|全体に)?(' + _AMOUNT + r')(万円|万|円)(?:を)?(?:上乗せ(?:して|したい)?|乗せて|のせて|足して|加えて)(?:ください)?[。！!]?')
_NEXT_QUESTION = re.compile(
    r'(?:(?:次は|次に)(?:何)?|何)(?:(?:を)?(?:する|したら|すれば)|どう(?:したら|すれば))?'
    r'(?:いい(?:ですか)?|よい(?:ですか)?|の)?'
)
_WELCOME = 'まず、見積書を選んでください。'
_MOTIONS = {
    'idle': 'taimiku-float 2.3s ease-in-out 2',
    'reading': 'taimiku-focus 1.35s ease-in-out infinite',
    'complete': 'taimiku-celebrate .7s ease-in-out 2',
}


def parse_words(words):
    text = unicodedata.normalize('NFKC', str(words or '')).strip()
    compact = re.sub(r'\s+', '', text)
    if not compact or len(text) > 1000:
        return {'kind': 'question', 'message': 'どうしたいか、一つだけ短く教えてください。'}
    if _NEXT_QUESTION.fullmatch(compact.rstrip('?。!')) or compact.rstrip('?。!') in ('どうすればいい', 'どうしたらいい'):
        return {'kind': 'next'}
    match = _MARKUP.fullmatch(compact)
    if match:
        try:
            value = Decimal(match[1].replace(',', '')) * (10000 if match[2] in ('万円', '万') else 1)
            if value != value.to_integral_value() or not 0 <= value <= 9999999999:
                raise ValueError()
            return {'kind': 'markup', 'amount': int(value)}
        except (InvalidOperation, ValueError):
            return {'kind': 'question', 'message': '上乗せする金額を、整数の円で教えてください。'}
    app = bool(re.search(r'アプリ|画面|ボタン|操作|表示|動作|真鯛|タイミク', compact))
    quote = bool(re.search(r'品目|数量|単価|見積金額|宛名|工事名|見積の内容', compact))
    if re.search(r'直|おかし|違|改善|不具合|使いにく|見づら|反応しない|開かない|押せない|止ま|エラー', compact):
        if app and not quote:
            return {'kind': 'app', 'description': text}
        if quote and not app:
            return {'kind': 'quote', 'description': text}
        return {'kind': 'clarify', 'description': text}
    return {'kind': 'question', 'message': '「次は何をする？」を押すか、「10万円乗せて」「画面がおかしい」のように教えてください。'}


def context_signature(state):
    from conversation_ui import widget_fingerprint
    return digest([state.get('_review_original_rows'), state.get('_review_assistant_rows'),
                   state.get('_guide_sources'), widget_fingerprint(state)])


def ask_next(state):
    state['_guide_question'] = '次は何をする？'
    state['_guide_reply'] = 'next'


def toggle_chat(state):
    state['_guide_chat_open'] = not state.get('_guide_chat_open', False)
    state['_guide_fish_clicked'] = True


def receive(state):
    words = str(state.get('guide_words', '')).strip()
    if not words or len(words) > 1000:
        return
    parsed = parse_words(words)
    state['_guide_question'] = words
    if parsed['kind'] == 'next':
        state['_guide_reply'] = 'next'
        return
    state.pop('_guide_pending', None)
    state.pop('_guide_reply', None)
    if state.get('_guide_feedback_kind') == 'app_details':
        state['_guide_report'] = (state['_guide_report_screen'], words)
        state['_guide_feedback_kind'] = 'app_summary'
        return
    state.pop('_guide_feedback_kind', None)
    state.pop('_guide_report', None)
    state.pop('_guide_report_screen', None)
    if parsed['kind'] == 'markup':
        if not state.get('_guide_ready'):
            state['_guide_reply'] = '先に、元の見積書と読み取り結果を確認してください。金額はまだ変えていません。'
        else:
            state['_guide_pending'] = {'amount': parsed['amount'], 'signature': context_signature(state)}
    elif parsed['kind'] in ('app', 'quote', 'clarify'):
        choose_feedback(state, parsed['kind'])
    else:
        state['_guide_reply'] = parsed['message']


def apply_markup(state):
    proposal = state.pop('_guide_pending', None)
    if not proposal or not state.get('_guide_ready') or proposal['signature'] != context_signature(state):
        state['_guide_reply'] = '内容が変わりました。原本と入力欄を確認して、もう一度伝えてください。'
        return False
    state['review_scope'] = '全体'
    state['review_target_mode'] = '上乗せ額'
    state['review_target_' + digest(['全体', '上乗せ額', '全体'])] = float(proposal['amount'])
    from pricing_options_ui import set_choice
    set_choice(state, None)
    for key in ('_review_preview', '_review_result', '_review_approval', '_review_proposal',
                '_review_assistant_apply', '_review_completed_markup'):
        state.pop(key, None)
    for key in list(state):
        if key.startswith('review_cap_override_'):
            state[key] = False
    state['_guide_reply'] = f"上乗せ欄に{proposal['amount']:,}円を入れました。下の検算と合計を確認してください。PDFはまだ作っていません。"
    return True


def enabled(st):
    return bool(st.session_state.get('_guide_enabled') and getattr(_LOCAL, 'slots', None))


def begin(st, *, access=None, help_enabled=True):
    state = st.session_state
    from guide_access import GuideAccess
    from guide_theme import load_theme
    theme=load_theme()
    _LOCAL.access=access if isinstance(access,GuideAccess) else GuideAccess()
    state['_guide_enabled'] = True
    _LOCAL.slots = None
    style='<style>[data-testid="stAppDeployButton"],[data-testid="InputInstructions"]{display:none!important}\n.st-key-character_hub{background:#f3f8f7;border:1px solid #c4ddd4!important;border-radius:16px!important;padding:12px!important;min-width:0;height:auto;overflow:visible}\n.st-key-character_hub button p,.guide-line{overflow-wrap:anywhere}\n@media(max-width:640px){.st-key-character_hub{padding:10px!important}.guide-line{font-size:17px!important}}\n.st-key-character_hub [data-testid="stBaseButton-primary"]{min-height:50px;font-size:18px;width:100%;border-radius:10px;background:#164f68;border-color:#164f68}\n.guide-next{display:block;text-align:center;background:#164f68;color:white!important;font-size:17px;font-weight:700;padding:13px;border-radius:10px;text-decoration:none!important;margin:6px 0}\n.guide-next:focus-visible{outline:3px solid #167291;outline-offset:3px}.guide-line{font-size:19px;line-height:1.6;color:#173e3a;font-weight:650;margin:.1rem 0 1rem}</style>'
    st.html(style.replace('#f3f8f7',theme['bubble']).replace('#164f68',theme['accent']).replace('#173e3a',theme['text']))
    picture = Path(__file__).parent / 'assets' / theme['character']
    chat_open = help_enabled and state.get('_guide_chat_open', False)
    avatar_style = None
    if help_enabled:
        st.html("""<style>
            .st-key-guide_launcher [data-testid="stHorizontalBlock"] {
                flex-wrap: nowrap; align-items: center; gap: .5rem;
            }
            .st-key-guide_launcher [data-testid="stColumn"]:first-child {
                flex: 0 0 68px; width: 68px; min-width: 0;
            }
            .st-key-guide_launcher [data-testid="stColumn"]:last-child {
                flex: 1 1 auto; width: auto; min-width: 0;
            }
            .st-key-guide_launcher .stButton > button,
            .st-key-guide_chat .stButton > button {
                background: #fff; color: #164f68; border: 1px solid #9ab5c4; box-shadow: none;
            }
            .st-key-guide_launcher .stButton > button:hover,
            .st-key-guide_chat .stButton > button:hover {
                background: #eaf5f5; color: #164f68; border-color: #164f68;
            }
            .st-key-guide_fish button {
                position: relative; width: 68px; min-width: 68px; height: 60px; padding: 0;
            }
            .st-key-guide_fish button::before {
                content: ""; position: absolute; inset: 0; pointer-events: none;
                background-repeat: no-repeat; background-position: center; background-size: 54px auto;
            }
            .st-key-guide_fish button p { font-size: 0; line-height: 0; }
            .st-key-guide_launcher button:focus-visible { outline: 3px solid #167291; outline-offset: 2px; }
            .st-key-guide_chat [data-testid="stText"] { white-space: pre-wrap; overflow-wrap: anywhere; }
            @keyframes taimiku-float { 50% { transform: translateY(-5px); } }
            @keyframes taimiku-focus { 50% { transform: translateX(6px) rotate(-9deg); } }
            @keyframes taimiku-celebrate { 45% { transform: translateY(-7px) rotate(10deg) scale(1.06); } }
            @keyframes taimiku-greet {
                0%, 77% { background-image: var(--guide-greet-picture); }
                35% { transform: translateY(-7px) rotate(-7deg) scale(1.12); }
            }
            @media (prefers-reduced-motion: reduce) {
                .st-key-guide_fish button::before { animation: none !important; }
            }
        </style>""")
        avatar_style = st.empty()
    with st.container(key='character_hub',border=True):
        if help_enabled:
            with st.container(key='guide_launcher'):
                avatar, launcher = st.columns([1, 5], vertical_alignment='center')
                avatar.button('真鯛の絵でチャットを閉じる' if chat_open else '真鯛の絵でチャットを開く',
                              key='guide_fish', on_click=toggle_chat, args=(state,))
                launcher.button('チャットを閉じる' if chat_open else theme['name'] + 'に聞く',
                                key='guide_open_chat', on_click=toggle_chat, args=(state,))
        else:
            st.image(str(picture), width=44)
        message=st.empty()
        body=st.empty()
        amount=st.empty()
        action=st.empty()
        response = None
        if chat_open:
            with st.container(key='guide_chat', border=True):
                st.markdown('**' + escape(theme['name']) + 'と話す**')
                st.button('次は何をする？', key='guide_ask_next', on_click=ask_next, args=(state,))
                response=st.empty()
                with st.form('guide_talk', clear_on_submit=True, border=False):
                    st.text_input('タイミクへの質問', key='guide_words', max_chars=1000,
                                  placeholder='例：次は何をしたらいい？')
                    st.form_submit_button('聞く', on_click=receive, args=(state,))
    _LOCAL.slots = {'message': message, 'body': body, 'amount': amount, 'action': action,
                    'response': response, 'avatar_style': avatar_style}
    _LOCAL.picture = picture
    _LOCAL.greet = state.pop('_guide_fish_clicked', False)
    avatar_motion(st, 'idle')
    if not state.get('_review_original_rows'):
        from guide_theme import line
        state['_guide_ready']=False
        state.pop('_guide_pending',None)
        phase(st,'見積書を選ぶ',line('welcome'))


def current_access():
    from guide_access import GuideAccess
    return getattr(_LOCAL,'access',GuideAccess())


def disable(st):
    from guide_access import GuideAccess
    st.session_state['_guide_enabled']=False
    _LOCAL.slots=None
    _LOCAL.access=GuideAccess()


def avatar_motion(st, mood):
    if not enabled(st) or _LOCAL.slots['avatar_style'] is None:
        return
    picture = _LOCAL.picture
    content = picture.read_bytes()
    image_type = 'svg+xml' if picture.suffix == '.svg' else 'png'

    def image_for(face):
        variant = content.replace(b'data-mood="idle"', f'data-mood="{face}"'.encode('ascii')) if picture.suffix == '.svg' else content
        return f'url("data:image/{image_type};base64,{b64encode(variant).decode("ascii")}")'

    motion = 'taimiku-greet .82s ease-out' if _LOCAL.greet and mood != 'reading' else _MOTIONS[mood]
    _LOCAL.slots['avatar_style'].html(f"""<style>
        .st-key-guide_fish button::before {{
            background-image: {image_for(mood)};
            --guide-greet-picture: {image_for('clicked')};
            animation: {motion};
        }}
    </style>""")


def phase(st, screen, message, *, next_instruction=None, mood=None):
    if not enabled(st):
        return
    st.session_state['_guide_screen'] = screen
    st.session_state['_guide_line'] = next_instruction or message
    _LOCAL.slots['message'].html('<p class="guide-line">' + escape(message) + '</p>')
    _LOCAL.slots['action'].empty()
    if mood:
        avatar_motion(st, mood)


def focus_reply(st, message):
    """Show the active repair conversation without changing the captured screen."""
    if enabled(st):
        _LOCAL.slots['body'].empty()
        _LOCAL.slots['message'].html('<p class="guide-line">' + escape(message) + '</p>')
        _LOCAL.slots['action'].empty()


def input_area(st):
    return _LOCAL.slots['body'].container() if enabled(st) else nullcontext()


def amount_area(st):
    return _LOCAL.slots['amount'].container() if enabled(st) else nullcontext()


def hide_amount(st):
    if enabled(st):
        _LOCAL.slots['amount'].empty()


def action_area(st):
    return _LOCAL.slots['action'].container() if enabled(st) else nullcontext()


def action_button(st, label, **options):
    with action_area(st):
        return st.button(label, **options)


def jump(st, label, target):
    if enabled(st) and re.fullmatch(r'#[A-Za-z0-9_-]+', target):
        with action_area(st):
            st.html('<a class="guide-next" href="' + escape(target) + '">' + escape(label) + '</a>')


def sources_checked(st, sources, rows, remaining, provisional):
    if not enabled(st):
        return
    st.session_state['_guide_sources'] = copy.deepcopy(sources)
    st.session_state['_guide_ready'] = bool(sources) and not remaining
    if remaining:
        first = remaining[0]
        checks = [c for c in first.get('printed_subtotal_checks', []) if c.get('status') != 'matched']
        if checks and checks[0].get('status') == 'variance':
            c = checks[0]
            difference = c.get('difference')
            amount = f'{abs(difference):,}円の' if type(difference) is int else ''
            line = f"{c.get('page', '?')}ページ目の小計に{amount}差があります。原本と明細を見比べましょう。"
            label = '差額と原本を確認する'
        elif checks:
            line = '小計の対象や読み取りを、まだ確かめられません。原本から確認しましょう。'
            label = '原本と読み取りを確認する'
        else:
            from guide_theme import line as guide_line
            line = guide_line('review')
            label = '読み取り結果を確認する'
        phase(st, '読み取り結果・差額を確認する', line)
        jump(st, label, '#cyca-source-' + first['id'])
    else:
        phase(st, '上乗せ額を入力する', '社内確認用の仮見積です。上乗せ額を入力できますが、提出用PDFは作れません。' if provisional
              else guide_text('markup'))


def choose_feedback(state, kind):
    state['_guide_feedback_kind'] = 'app_details' if kind == 'app' else kind
    if kind == 'app':
        state['_guide_report_screen'] = state.get('_guide_screen', '見積書を選ぶ')


def close_feedback(state):
    for key in ('_guide_feedback_kind', '_guide_reply', '_guide_question',
                '_guide_pending', '_guide_report', '_guide_report_screen'):
        state.pop(key, None)


def finish(st):
    if not enabled(st):
        return
    state = st.session_state
    pending = state.get('_guide_pending')
    if pending and pending['signature'] != context_signature(state):
        state.pop('_guide_pending', None)
        state['_guide_reply'] = '入力が変わったので、前の案は取り消しました。もう一度伝えてください。'
        pending = None
    response = _LOCAL.slots['response']
    if response is None:
        return
    with response.container():
        if question := state.get('_guide_question'):
            st.text('あなた：' + question)
        reply = state.get('_guide_reply')
        if reply:
            st.info(state.get('_guide_line', _WELCOME) if reply == 'next' else reply)
        kind = state.get('_guide_feedback_kind')
        if kind == 'clarify':
            st.write('直したいのは、見積の内容ですか？ 画面の動きですか？')
            left, right = st.columns(2)
            left.button('見積の内容のこと', key='guide_kind_quote', on_click=choose_feedback, args=(state, 'quote'))
            right.button('画面やアプリのこと', key='guide_kind_app', on_click=choose_feedback, args=(state, 'app'))
        elif kind == 'quote':
            st.write('どの品目・金額・宛名を、どう直したいですか？ 原本と入力欄を見ながら確認しましょう。')
            st.caption('ここでは見積を自動で書き換えません。上乗せ額は「10万円乗せて」のように伝えられます。')
            st.button('案内に戻る', key='guide_back_quote', on_click=close_feedback, args=(state,))
        elif kind == 'app_details':
            screen = state['_guide_report_screen']
            st.info(f'「{screen}」の画面で、何が起きましたか？ 別の画面で起きた場合は、その画面名も教えてください。')
            st.caption('お客様の名前や見積の内容は書かず、ボタン名やエラーの様子だけ教えてください。')
            st.button('修正依頼をやめる', key='guide_cancel_report', on_click=close_feedback, args=(state,))
        elif kind == 'app_summary':
            screen, description = state['_guide_report']
            st.markdown('**修正依頼の下書き**')
            st.code(f'相談を始めた画面：{screen}\n起きたこと：{description}', language=None)
            st.caption('この画面だけに表示しています。必要に応じて内容をコピーしてください。')
            st.button('下書きを消す', key='guide_clear_report', on_click=close_feedback, args=(state,))
        if pending:
            st.info(f"見積全体に{pending['amount']:,}円を上乗せする案です。入力欄に入れて確認しますか？")
            st.button('この金額を入力欄に入れて確認する', key='guide_apply_markup',
                      on_click=apply_markup, args=(state,))
