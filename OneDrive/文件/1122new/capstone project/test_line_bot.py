"""離線測試：python -m unittest test_line_bot.py；不會發送 LINE 訊息。"""
import base64
import hashlib
import hmac
import importlib
import sys
import types
import unittest
from datetime import datetime
from unittest.mock import patch

# 測試只需 Python 標準庫；HTTP 與 FastAPI 在此替換為測試介面。
if importlib.util.find_spec('fastapi') is None:
    fake = types.ModuleType('fastapi')
    fake.Header = lambda **kwargs: kwargs.get('default')
    fake.HTTPException = type('HTTPException', (Exception,), {})
    fake.Request = object
    sys.modules['fastapi'] = fake
if importlib.util.find_spec('httpx') is None:
    sys.modules['httpx'] = types.ModuleType('httpx')
import line_bot

class Query:
    def __init__(self, db, table):
        self.db, self.name, self.filters, self.change = db, table, {}, None
    def select(self, *_args): return self
    def eq(self, k, v): self.filters[k] = v; return self
    def update(self, change): self.change = change; return self
    def execute(self):
        rows = [r for r in self.db.rows[self.name] if all(r.get(k) == v for k,v in self.filters.items())]
        if self.change:
            for row in rows: row.update(self.change)
        return types.SimpleNamespace(data=rows)
class DB:
    def __init__(self, status='confirmed', enabled=True):
        self.rows = {
            'line_links': [{'patient_id':'p1','line_user_id':'U1','enabled':enabled}],
            'appointments': [{'id':'a1','doctor':'醫師','appointment_date':'2026-10-05','time_slot':'早上','status':status}],
            'line_outbox': [{'id':'job1','patient_id':'p1','event_key':'reminder:a1:2026-10-05:早上:醫師','message':'提醒','attempts':1}]}
    def table(self, name): return Query(self, name)
    def rpc(self, *_args): return types.SimpleNamespace(execute=lambda: types.SimpleNamespace(data=self.rows['line_outbox']))
class Tests(unittest.TestCase):
    def test_signature_tampering(self):
        body=b'{"events":[]}'
        sig=base64.b64encode(hmac.new(b'secret',body,hashlib.sha256).digest()).decode()
        self.assertTrue(line_bot.valid_signature(body,sig,'secret'))
        self.assertFalse(line_bot.valid_signature(body+b' ',sig,'secret'))
        self.assertFalse(line_bot.valid_signature(body,sig,''))
    def run_job(self, db, fails=False):
        with patch.object(line_bot,'line_request',side_effect=RuntimeError() if fails else None) as send:
            line_bot.run_jobs(db,datetime(2026,10,4,8))
            return send
    def test_cancelled_reminder_skipped(self):
        db=DB(status='cancelled');send=self.run_job(db)
        send.assert_not_called();self.assertEqual(db.rows['line_outbox'][0]['status'],'skipped')
    def test_unlinked_disabled_skipped(self):
        db=DB(enabled=False);self.run_job(db).assert_not_called()
    def test_changed_appointment_skipped(self):
        db=DB();db.rows['appointments'][0]['time_slot']='下午'
        self.run_job(db).assert_not_called()
    def test_send_marks_sent_and_uses_same_key(self):
        db=DB();send=self.run_job(db)
        self.assertEqual(send.call_args.args[2],'job1')
        self.assertEqual(db.rows['line_outbox'][0]['status'],'sent')
    def test_failure_returns_to_queue(self):
        db=DB();self.run_job(db,True)
        self.assertEqual(db.rows['line_outbox'][0]['status'],'pending')
        self.assertEqual(db.rows['line_outbox'][0]['last_error'],'RuntimeError')


class EventDB:
    """假資料庫：只記錄已處理的事件編號；broken=True 模擬資料庫連不上。"""
    def __init__(self, broken=False):
        self.done, self.broken = [], broken
    def table(self, name):
        db = self
        class Q:
            def select(self, *_a): return self
            def eq(self, _k, v): self.value = v; return self
            def upsert(self, row, on_conflict=''): db.done.append(row['event_id']); return self
            def update(self, _c): return self
            def execute(self):
                if db.broken or name != 'line_webhook_events': raise RuntimeError('db down')
                return types.SimpleNamespace(data=[{'event_id': e} for e in db.done if e == getattr(self, 'value', None)])
        return Q()

def text_event(eid, text='你好', redelivery=False):
    return {'type': 'message', 'webhookEventId': eid, 'replyToken': 'r-' + eid,
            'deliveryContext': {'isRedelivery': redelivery},
            'source': {'type': 'user', 'userId': 'U1'}, 'message': {'type': 'text', 'text': text}}

class WebhookTests(unittest.TestCase):
    def setUp(self):
        line_bot._seen.clear(); line_bot._events_table_ok = True
    def run_events(self, db, events, chat=None, send=None):
        with patch.object(line_bot, 'handle_chat', side_effect=chat or (lambda *_a: line_bot.text_message('ok'))) as handled, \
             patch.object(line_bot, 'line_request', side_effect=send) as sent:
            return line_bot.process_events(db, events), handled, sent
    def test_same_event_only_handled_once(self):
        db = EventDB()
        failed, handled, _ = self.run_events(db, [text_event('e1'), text_event('e1', redelivery=True)])
        self.assertEqual((failed, handled.call_count, db.done), (0, 1, ['e1']))
    def test_redelivery_after_restart_skipped_if_done(self):
        db = EventDB(); db.done.append('e1')   # 重啟前已處理成功，記憶體沒有紀錄
        _, handled, _ = self.run_events(db, [text_event('e1', redelivery=True)])
        handled.assert_not_called()
    def test_redelivery_processed_if_first_try_failed(self):
        db = EventDB()
        def boom(*_a): raise RuntimeError('down')
        failed, _, _ = self.run_events(db, [text_event('e1')], chat=boom, send=boom)   # 處理失敗、連「請稍後再試」也送不出去
        self.assertEqual((failed, db.done), (1, []))
        failed, handled, _ = self.run_events(db, [text_event('e1', redelivery=True)])
        self.assertEqual((failed, handled.call_count, db.done), (0, 1, ['e1']))
    def test_error_replies_busy_and_other_events_continue(self):
        db = EventDB()
        def chat(_db, _uid, text):
            if text == '壞': raise RuntimeError('x')
            return line_bot.text_message('ok')
        failed, handled, sent = self.run_events(db, [text_event('e1', '壞'), text_event('e2')], chat=chat)
        self.assertEqual((failed, handled.call_count, sent.call_count), (0, 2, 2))
        self.assertEqual(sent.call_args_list[0].args[1]['messages'][0]['text'], line_bot.BUSY_TEXT)
    def test_reply_failure_does_not_redo_action(self):
        db = EventDB()
        failed, _, _ = self.run_events(db, [text_event('e1')], send=RuntimeError('token expired'))
        self.assertEqual((failed, db.done), (0, ['e1']))   # 動作已做完，不要求重送
    def test_works_without_events_table(self):
        db = EventDB(broken=True)
        failed, handled, _ = self.run_events(db, [text_event('e1'), text_event('e1', redelivery=True)])
        self.assertEqual((failed, handled.call_count), (0, 1))
    def test_scheduler_needs_token_and_can_be_disabled(self):
        with patch.dict('os.environ', {'LINE_CHANNEL_ACCESS_TOKEN': ''}):
            self.assertFalse(line_bot.start_scheduler(lambda: None))
        with patch.dict('os.environ', {'LINE_CHANNEL_ACCESS_TOKEN': 't', 'LINE_SCHEDULER': 'off'}):
            self.assertFalse(line_bot.start_scheduler(lambda: None))

if __name__=='__main__': unittest.main()
