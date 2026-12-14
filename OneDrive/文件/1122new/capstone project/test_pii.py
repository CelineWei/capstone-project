"""送給 OpenAI 前的個資遮蔽測試（不需要金鑰）：python test_pii.py"""
import json
import unittest
from types import SimpleNamespace

import agent_llm
import answer_mapper
from pii import mask_name, mask_pii, mask_pii_deep


class FakeClient:
    """記錄送出的 messages，回傳固定內容。"""
    def __init__(self, content='{}'):
        self.sent = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.content = content

    def _create(self, **kw):
        self.sent.append(kw["messages"])
        msg = SimpleNamespace(content=self.content, tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


class PiiTests(unittest.TestCase):
    def test_ids_and_phones_masked_dates_kept(self):
        t = mask_pii("我是A123456789，電話0912-345-678，11/20 跌倒，痛 2 週")
        self.assertNotIn("A123456789", t)
        self.assertNotIn("0912", t)
        self.assertIn("11/20", t)
        self.assertIn("2 週", t)

    def test_deep_and_name(self):
        self.assertEqual(mask_pii_deep({"a": ["A123456789"], "b": 3}), {"a": ["[身分證]"], "b": 3})
        self.assertEqual(mask_name("王小明膝蓋痛，想掛高醫師", ["王小明", "王"]), "[姓名]膝蓋痛，想掛高醫師")

    def test_answer_mapper_sends_masked_text(self):
        client = FakeClient('{"option": null}')
        answer_mapper.map_answer("膝關節", "duration", "痛多久了？", ["一週內", "一個月以上"],
                                 "大概兩個禮拜，我電話0912345678", client=client)
        sent = json.dumps(client.sent, ensure_ascii=False)
        self.assertNotIn("0912345678", sent)

    def test_agent_does_not_send_profile_name(self):
        client = FakeClient("好的，請問哪裡不舒服？")
        tools = SimpleNamespace(doctors={"高醫師": {"departments": ["脊椎外科"]}})
        agent_llm.handle_turn_llm(None, "王小明我膝蓋痛", tools,
                                  profile={"name": "王小明", "id_number": "A123456789", "birth_date": "1990-01-01", "phone": "0912345678"},
                                  client=client, model="test")
        sent = json.dumps(client.sent, ensure_ascii=False)
        for secret in ("王小明", "A123456789", "0912345678"):
            self.assertNotIn(secret, sent)
        self.assertIn("膝蓋痛", sent)


if __name__ == "__main__":
    unittest.main(verbosity=2)
