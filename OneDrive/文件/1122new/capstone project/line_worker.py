"""獨立執行 LINE 通知排程：python line_worker.py"""
import time
import os
import logging
from logging.handlers import RotatingFileHandler
import line_bot
from dotenv import load_dotenv
from supabase import create_client
from pathlib import Path
load_dotenv(Path(__file__).with_name('.env'))

LOG_PATH = Path(__file__).with_name('line_worker.log')
log = logging.getLogger('line_worker')


def setup_logging():
    log.setLevel(logging.INFO)
    fmt = logging.Formatter('%(asctime)s %(levelname)s %(message)s')
    for handler in (RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding='utf-8'),
                    logging.StreamHandler()):
        handler.setFormatter(fmt)
        log.addHandler(handler)


if __name__ == '__main__':
    setup_logging()
    db = create_client(os.environ['SUPABASE_URL'], os.environ['SUPABASE_SERVICE_ROLE_KEY'])
    if not os.getenv('LINE_CHANNEL_ACCESS_TOKEN'):
        raise SystemExit('請先設定 LINE_CHANNEL_ACCESS_TOKEN')
    log.info('LINE 通知排程已啟動；按 Ctrl+C 停止。紀錄檔：%s', LOG_PATH.name)
    fails = 0
    while True:
        try:
            line_bot.run_jobs(db)
            if fails:
                log.info('排程已恢復正常（先前連續失敗 %d 次）', fails)
            fails = 0
        except Exception as exc:
            fails += 1
            # 只記錯誤類型與前 200 字，避免個資進日誌；完整堆疊只在除錯時才需要
            log.error('排程失敗（連續第 %d 次）：%s：%s', fails, type(exc).__name__, str(exc)[:200])
        # 連續失敗時拉長間隔（最多 5 分鐘），避免網路斷線時狂刷
        time.sleep(min(60 * (2 ** min(fails, 3)) if fails else 60, 300))
