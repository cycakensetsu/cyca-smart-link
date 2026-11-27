"""Exercise the native chat widgets, live stage routing and report boundary."""
import unittest

from streamlit.testing.v1 import AppTest


GUIDE_FLOW = '''
import streamlit as st
from beginner_intake_ui import render_read_button
from character_guide import avatar_motion, begin, finish, phase, sources_checked
from guide_theme import line

step = st.selectbox('試験の段階', ['開始', '選択後', '差額あり', '上乗せ', '金額確認', '最終確認', '保存'])
state = st.session_state
begin(st)
if step == '選択後':
    render_read_button(st, '見積書を読み取る', guided=True, active=False)
    if st.session_state.get('reading'):
        avatar_motion(st, 'reading')
if step in ('差額あり', '上乗せ', '金額確認', '最終確認', '保存'):
    source = {'id': 'fictional', 'printed_subtotal_checks': [
        {'status': 'variance', 'difference': 15000, 'page': 2}
    ]}
    state['_review_original_rows'] = [{'name': '架空品目'}]
    sources_checked(st, [source], [], [source] if step == '差額あり' else [], False)
if step == '金額確認':
    phase(st, '最終金額を確認する', line('preview', total=709500))
if step == '最終確認':
    phase(st, 'PDF作成前の最終確認', line('confirm', total=709500))
if step == '保存':
    phase(st, 'PDFをPCに保存する', line('save'), mood='complete')
finish(st)
'''


def send(chat, words):
    chat.text_input(key='guide_words').set_value(words)
    next(button for button in chat.button if button.label == '聞く').click().run()


class TaimikuChatTests(unittest.TestCase):
    def test_avatar_responds_to_click_and_tracks_processing_and_completion(self):
        chat = AppTest.from_string(GUIDE_FLOW).run()

        def displayed_animation(motion):
            return any(f'animation: {motion}' in entry.proto.body for entry in chat.get('html'))

        self.assertTrue(displayed_animation('taimiku-float'))
        chat.button(key='guide_fish').click().run()
        self.assertTrue(displayed_animation('taimiku-greet'))
        chat.session_state['reading'] = True
        chat.selectbox[0].select('選択後').run()
        self.assertTrue(displayed_animation('taimiku-focus'))
        chat.selectbox[0].select('保存').run()
        self.assertTrue(displayed_animation('taimiku-celebrate'))

    def test_fish_label_and_next_question_follow_the_current_step(self):
        chat = AppTest.from_string(GUIDE_FLOW).run()
        self.assertFalse(chat.text_input)
        chat.button(key='guide_open_chat').click().run()
        self.assertTrue(chat.text_input)
        chat.button(key='guide_fish').click().run()
        self.assertFalse(chat.text_input)
        chat.button(key='guide_fish').click().run()
        send(chat, '次は何をしたらいい？')
        self.assertEqual([item.value for item in chat.info], ['まず、見積書を選んでください。'])
        for step, expected in (
            ('選択後', '「見積書を読み取る」を押して'),
            ('差額あり', '2ページ目の小計に15,000円の差'),
            ('上乗せ', '上乗せする金額を入力'),
            ('金額確認', '「この金額で次へ」を押して'),
            ('最終確認', '「はい、PDFを作る」を押して'),
            ('保存', '「PDFを保存」を押して'),
        ):
            with self.subTest(step=step):
                chat.selectbox[0].select(step).run()
                chat.button(key='guide_ask_next').click().run()
                self.assertFalse(chat.exception)
                self.assertEqual(len(chat.info), 1)
                self.assertIn(expected, chat.info[0].value)

    def test_repair_summary_stays_in_the_session_and_does_not_change_the_estimate(self):
        chat = AppTest.from_string(GUIDE_FLOW).run()
        chat.selectbox[0].select('上乗せ').run()
        chat.button(key='guide_fish').click().run()
        send(chat, 'タイミクを押しても反応しない')
        self.assertIn('「上乗せ額を入力する」の画面で、何が起きましたか？', chat.info[0].value)
        original = list(chat.session_state['_review_original_rows'])
        send(chat, '金額確認画面で「この金額で次へ」を押すと動きません。')
        self.assertEqual(chat.code[0].value, '相談を始めた画面：上乗せ額を入力する\n'
                         '起きたこと：金額確認画面で「この金額で次へ」を押すと動きません。')
        self.assertEqual(chat.session_state['_review_original_rows'], original)
        self.assertNotIn('_review_approval', chat.session_state)
        separate = AppTest.from_string(GUIDE_FLOW).run()
        separate.button(key='guide_fish').click().run()
        self.assertFalse(separate.code)
        chat.button(key='guide_clear_report').click().run()
        self.assertFalse(chat.code)

    def test_markup_changes_only_after_applying_the_proposal(self):
        from estimate_review import digest

        chat = AppTest.from_string(GUIDE_FLOW).run()
        chat.button(key='guide_fish').click().run()
        send(chat, '10万円乗せて')
        self.assertIn('金額はまだ変えていません', chat.info[0].value)
        chat.selectbox[0].select('上乗せ').run()
        send(chat, '10万円乗せて')
        amount_key = 'review_target_' + digest(['全体', '上乗せ額', '全体'])
        self.assertNotIn(amount_key, chat.session_state)
        chat.button(key='guide_apply_markup').click().run()
        self.assertEqual(chat.session_state[amount_key], 100000)
        self.assertNotIn('_review_approval', chat.session_state)
