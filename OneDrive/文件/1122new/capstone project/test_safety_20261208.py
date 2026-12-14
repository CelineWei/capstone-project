"""2026-12-08 安全性修改的測試：警訊說法、警訊題再問一次、使用前說明同意、掛號要有同意。離線執行，不呼叫 OpenAI。"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.stdout.reconfigure(encoding='utf-8')
import agent  # noqa: E402
from clinical_demo import POLICIES, assess, summarize  # noqa: E402
from consent import CONSENT_VERSION, CONSENT_REQUIRED_MESSAGE  # noqa: E402

ROOT = Path(__file__).resolve().parent


def tools(book=None):
    return agent.AgentTools(
        questions=lambda part: POLICIES[part]['questions'],
        next_available=lambda *a: {'status': 'error', 'message': '測試無時段'},
        clinic_schedule=lambda *a: {}, book=book or (lambda *a: {'status': 'error', 'message': '不可寫入'}),
        history=lambda *a: {}, cancel=lambda *a: {}, reschedule=lambda *a: {},
        rag=lambda *a: {'answer': '示範'}, doctors={}, category_labels={'脊椎外科': '脊椎'}, referral_categories={})


class RuleTests(unittest.TestCase):
    def test_breath_not_split(self):
        """「喘不過氣」裡的「不過」不能被當成轉折詞切開。"""
        self.assertEqual(assess({'emergency_screen': '車禍之後脖子很痛，有點喘不過氣'}, '頸椎')['level'], 'emergency')
        # 真正的轉折「不過」仍要切開，否定只作用在自己那一句
        self.assertEqual(assess({'emergency_screen': '沒有胸痛，不過喘不過氣'}, '頸椎')['level'], 'emergency')

    def test_paraphrase_and_taigi(self):
        for part, text in [('腰椎', '想尿尿但是都解不出來'), ('腰椎', '尿攏放袂出來'), ('外傷', '骨頭凸出來，血流袂停'),
                           ('髖關節', '阿嬤跌倒後就站不起來了'), ('肩關節', '左肩痛，胸口悶悶的還冒冷汗')]:
            self.assertIn(assess({'emergency_screen': text}, part)['level'], ('emergency', 'urgent'), text)

    def test_negation_still_works(self):
        for part, text in [('頸椎', '脖子痠，手不會麻'), ('腰椎', '腰痠痠，無發燒'), ('外傷', '跌倒擦傷，沒有變形也沒有流血')]:
            self.assertNotIn(assess({'emergency_screen': text, 'urgent_screen': text}, part)['level'], ('emergency', 'urgent'), text)

    def test_non_ortho_taigi(self):
        self.assertEqual(agent.detect_non_ortho('頭殼痛'), '神經內科')
        self.assertEqual(agent.detect_non_ortho('腹肚痛'), '腸胃內科')


@patch.object(agent, 'map_answer', return_value=None)
class ReaskTests(unittest.TestCase):
    def test_unclear_screen_answer_is_asked_again_once(self, _):
        r = agent.handle_turn(None, '我膝蓋痛', tools())
        self.assertEqual(r['state']['clinical_question_key'], 'emergency_screen')
        r = agent.handle_turn(r['state'], '還好吧，應該是普通的痛', tools())
        self.assertIn('不太確定', r['reply'])
        self.assertEqual(r['quick_replies'], agent.SCREEN_REASK_OPTIONS)
        self.assertNotIn('emergency_screen', r['state']['answers'])
        self.assertEqual(r['state']['answers']['emergency_screen__first'], '還好吧，應該是普通的痛')
        r = agent.handle_turn(r['state'], '以上都沒有', tools())
        self.assertEqual(r['state']['answers']['emergency_screen'], '以上都沒有')
        self.assertEqual(r['state']['clinical_question_key'], 'urgent_screen')
        # 第一次的原話要出現在給醫師的摘要
        report = summarize('膝關節', r['state']['answers'])['patient_report']
        self.assertTrue(any('第一次回答' in x['value'] for x in report))

    def test_explicit_unsure_is_not_reasked(self, _):
        r = agent.handle_turn(None, '我膝蓋痛', tools())
        r = agent.handle_turn(r['state'], '不確定', tools())
        self.assertNotIn('不太確定', r['reply'])
        self.assertEqual(r['state']['clinical_question_key'], 'urgent_screen')

    def test_second_unclear_answer_moves_on(self, _):
        r = agent.handle_turn(None, '我膝蓋痛', tools())
        r = agent.handle_turn(r['state'], '普通的痛', tools())
        r = agent.handle_turn(r['state'], '就普通的痛啊', tools())
        self.assertEqual(r['state']['clinical_question_key'], 'urgent_screen')


@patch.object(agent, 'map_answer', return_value=None)
class ConsentChatTests(unittest.TestCase):
    def test_line_asks_consent_then_continues(self, _):
        r = agent.handle_turn(None, '我膝蓋痛', tools(), require_consent=True)
        self.assertEqual(r['state']['step'], 'consent')
        self.assertIn('OpenAI', r['reply'])
        r = agent.handle_turn(r['state'], '同意', tools(), require_consent=True)
        self.assertEqual(r['state']['consent_version'], CONSENT_VERSION)
        self.assertEqual(r['state']['step'], 'qa')  # 接著處理剛剛說的膝蓋痛
        r = agent.handle_turn(r['state'], '重新開始', tools(), require_consent=True)
        self.assertEqual(r['state'].get('consent_version'), CONSENT_VERSION)

    def test_emergency_before_consent(self, _):
        r = agent.handle_turn(None, '腰痛而且尿不出來', tools(), require_consent=True)
        self.assertTrue(r['done'])
        self.assertIn('急診', r['reply'])

    def test_decline(self, _):
        r = agent.handle_turn(None, '我膝蓋痛', tools(), require_consent=True)
        r = agent.handle_turn(r['state'], '不同意', tools(), require_consent=True)
        self.assertNotEqual(r['state']['step'], 'qa')
        self.assertFalse(r['state'].get('consent_version'))
        self.assertIn('櫃台', r['reply'])

    def test_web_chat_does_not_ask(self, _):
        r = agent.handle_turn(None, '我膝蓋痛', tools())
        self.assertEqual(r['state']['step'], 'qa')


class BookingConsentTests(unittest.TestCase):
    def test_booking_without_consent_rejected(self):
        import app
        from fastapi.testclient import TestClient
        payload = {'name': '測試病患', 'id_number': 'A123456789', 'department': '脊椎外科', 'doctor': '高醫師',
                   'slot': '2026-12-14 早上 09:00 - 12:00', 'birth_date': '1990/01/01', 'phone': '0912345678'}
        with patch.object(app.db, 'supabase', None), TestClient(app.app) as client:
            r = client.post('/api/booking/confirm', json=payload).json()
            self.assertEqual(r['message'], CONSENT_REQUIRED_MESSAGE)
            r = client.post('/api/booking/confirm', json={**payload, 'consent_version': CONSENT_VERSION}).json()
            self.assertNotEqual(r['message'], CONSENT_REQUIRED_MESSAGE)  # 有同意就往下走（這裡沒有資料庫）


class ChatBookingTests(unittest.TestCase):
    def test_chat_tool_booking_does_not_crash_on_header_default(self):
        """聊天助理直接呼叫掛號函式時，authorization 不能是 FastAPI 的 Header 物件（曾出現 'Header' object has no attribute 'startswith'）。"""
        import app
        payload = {'name': '測試病患', 'id_number': 'A123456789', 'department': '脊椎外科', 'doctor': '高醫師',
                   'slot': '2026-12-14 早上 09:00 - 12:00', 'birth_date': '1990/01/01', 'phone': '0912345678',
                   'consent_version': CONSENT_VERSION}
        fake_db = type('FakeDB', (), {'table': lambda self, name: (_ for _ in ()).throw(RuntimeError('stop-here'))})()
        with patch.object(app.db, 'supabase', fake_db), patch.object(app, 'patient_from_token', side_effect=AssertionError('不應讀取登入憑證')):
            r = app.AGENT_TOOLS.book(payload)
        self.assertNotIn('startswith', r['message'])
        self.assertIn('stop-here', r['message'])  # 走到資料庫這一步才停，代表沒有在登入憑證那裡出錯


class FrontEndTests(unittest.TestCase):
    def test_no_google_apps_script_and_consent_version_matches(self):
        for name in ('index.html', 'dist/app.js'):
            text = (ROOT / name).read_text(encoding='utf-8')
            self.assertNotIn('script.google.com', text, name)
            self.assertIn(CONSENT_VERSION, text, name)
        self.assertIn('const REHAB_ENABLED = false;', (ROOT / 'index.html').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
