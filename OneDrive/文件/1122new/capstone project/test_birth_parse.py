"""生日各種寫法的解析測試（聊天助理、掛號表單、查詢紀錄共用）。執行：python -m unittest test_birth_parse -v"""
import unittest
from datetime import date
from agent import parse_birth, parse_person

OK = {
    "1990/01/01": "1990/01/01", "1990-1-1": "1990/01/01", "1990.01.01": "1990/01/01", "1990 1 1": "1990/01/01",
    "1990年1月1日": "1990/01/01", "民國79年1月1日": "1990/01/01", "79年1月1日": "1990/01/01", "79/01/01": "1990/01/01",
    "19900101": "1990/01/01", "0790101": "1990/01/01", "790101": "1990/01/01", "１９９０／０１／０１": "1990/01/01",
    "民國七十九年一月一日": "1990/01/01", "一九九零年一月一日": "1990/01/01", "我生日是79年1月1號": "1990/01/01",
    "民國100年12月31日": "2011/12/31",
}
BAD = ["1990/02/30", "2099/01/01", "01/01/1990", "我不知道", ""]


class BirthParseTests(unittest.TestCase):
    def test_accepted_formats(self):
        for text, expected in OK.items():
            with self.subTest(text=text):
                self.assertEqual(parse_birth(text, today=date(2026, 11, 6)), expected)

    def test_rejected(self):
        for text in BAD:
            with self.subTest(text=text):
                self.assertIsNone(parse_birth(text, today=date(2026, 11, 6)))

    def test_id_and_phone_not_mistaken_for_birth(self):
        self.assertEqual(parse_person("A123456789 0912345678 民國79年1月1日"),
                         {"id_number": "A123456789", "phone": "0912345678", "birth": "1990/01/01"})
        self.assertNotIn("birth", parse_person("我是王小明 A123456789 手機0912345678"))


if __name__ == "__main__":
    unittest.main()
