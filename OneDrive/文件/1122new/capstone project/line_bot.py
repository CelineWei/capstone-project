"""LINE webhook、一次性綁定碼與可靠通知佇列。"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import httpx
from fastapi import Header, HTTPException, Request


def valid_signature(body, signature, secret):
    expected = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
    return bool(secret and signature and hmac.compare_digest(expected, signature))


def line_request(path, payload, retry_key=None):
    token = os.getenv('LINE_CHANNEL_ACCESS_TOKEN')
    if not token:
        raise RuntimeError('LINE_CHANNEL_ACCESS_TOKEN 尚未設定')
    headers = {'Authorization': 'Bearer ' + token}
    if retry_key:
        headers['X-Line-Retry-Key'] = retry_key
    with httpx.Client(timeout=15) as client:
        response = client.post('https://api.line.me/v2/bot/message/' + path,
                               headers=headers, json=payload)
    if retry_key and response.status_code == 409 and response.headers.get('x-line-accepted-request-id'):
        return
    response.raise_for_status()


FAIL_WINDOW = 600
MAX_FAILS_PER_USER = 5
MAX_FAILS_TOTAL = 40
_fails = []  # (時間, line_user_id)：綁定碼輸入錯誤紀錄，擋暴力猜碼


def _too_many_fails(uid):
    now = time.time()
    _fails[:] = [f for f in _fails if now - f[0] < FAIL_WINDOW]
    return len(_fails) >= MAX_FAILS_TOTAL or sum(1 for f in _fails if f[1] == uid) >= MAX_FAILS_PER_USER


def install(app, db_getter, patient_from_token):
    def database():
        db = db_getter()
        if db is None:
            raise HTTPException(503, 'Supabase 尚未設定')
        return db

    def patient(auth):
        p = patient_from_token(auth)
        if not p:
            raise HTTPException(401, '請先登入病患帳號')
        return p

    @app.get('/api/line/status')
    def line_status(authorization: str = Header(default='')):
        p = patient(authorization)
        rows = database().table('line_links').select('enabled').eq('patient_id', str(p['id'])).execute().data
        return {'status': 'success', 'linked': bool(rows), 'enabled': bool(rows and rows[0]['enabled'])}

    @app.post('/api/line/link-code')
    def create_code(authorization: str = Header(default='')):
        p = patient(authorization)
        if not os.getenv('LINE_CHANNEL_SECRET') or not os.getenv('LINE_CHANNEL_ACCESS_TOKEN'):
            raise HTTPException(503, '診所尚未設定 LINE Bot')
        code = secrets.token_hex(4).upper()  # 8 碼，方便手機輸入；靠 10 分鐘有效期與錯誤次數限制防猜
        database().table('line_link_codes').upsert({
            'patient_id': str(p['id']), 'code_hash': hashlib.sha256(code.encode()).hexdigest(),
            'expires_at': (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
        }, on_conflict='patient_id').execute()
        return {'status': 'success', 'code': code, 'expires_minutes': 10,
                'message': '加診所 LINE 好友後，於一對一聊天傳送：綁定 ' + code,
                'friend_url': os.getenv('LINE_FRIEND_URL', '')}

    @app.delete('/api/line/link')
    def unlink(authorization: str = Header(default='')):
        p = patient(authorization)
        db = database()
        db.table('line_links').delete().eq('patient_id', str(p['id'])).execute()
        db.table('line_link_codes').delete().eq('patient_id', str(p['id'])).execute()
        db.table('line_outbox').update({'status': 'skipped'}).eq('patient_id', str(p['id'])).in_('status', ['pending', 'processing']).execute()
        return {'status': 'success'}

    @app.post('/api/line/webhook')
    async def webhook(request: Request):
        raw = await request.body()
        secret = os.getenv('LINE_CHANNEL_SECRET', '')
        if not secret:
            raise HTTPException(503, 'LINE 尚未設定')
        if not valid_signature(raw, request.headers.get('x-line-signature', ''), secret):
            raise HTTPException(401, '簽章不符')
        try:
            events = json.loads(raw).get('events', [])
        except ValueError:
            raise HTTPException(400, 'JSON 格式錯誤')
        db = database()
        # 查資料庫、呼叫 LINE 都要等網路，丟到背景執行緒做，才不會卡住其他人的網頁掛號。
        from starlette.concurrency import run_in_threadpool
        if await run_in_threadpool(process_events, db, events):
            raise HTTPException(500, '部分事件處理失敗')  # 讓 LINE 稍後重送（只會重做沒成功的那幾則）
        return {'status': 'ok'}

    @app.on_event('startup')
    def _start_line_scheduler():
        start_scheduler(db_getter)


# ===== Webhook 事件處理 =====
SEEN_TTL = 3600
_seen = {}  # webhookEventId -> 開始處理的時間；擋掉同一則事件被處理兩次
_seen_lock = threading.Lock()
_events_table_ok = True  # sql/010_line_webhook_events.sql 還沒執行時改成 False，只用記憶體去重


def _claim_event(db, event):
    """這則事件還沒處理過才回傳 True。LINE 重送時，只跳過「真的處理成功過」的事件。"""
    global _events_table_ok
    eid = event.get('webhookEventId')
    redelivery = event.get('deliveryContext', {}).get('isRedelivery')
    if not eid:
        return not redelivery
    now = time.time()
    with _seen_lock:
        for old in [k for k, t in _seen.items() if now - t > SEEN_TTL]:
            del _seen[old]
        if eid in _seen:
            return False
        _seen[eid] = now
    if redelivery and _events_table_ok:  # 後端重啟過，記憶體沒有紀錄，改查資料庫
        try:
            if db.table('line_webhook_events').select('event_id').eq('event_id', eid).execute().data:
                return False
        except Exception:
            _events_table_ok = False
            print('⚠️ 尚未執行 sql/010_line_webhook_events.sql，LINE 重送去重只在後端沒重啟時有效。')
    return True


def _finish_event(db, event, ok):
    global _events_table_ok
    eid = event.get('webhookEventId')
    if not eid:
        return
    if not ok:
        with _seen_lock:
            _seen.pop(eid, None)  # 沒成功：讓 LINE 重送時可以再處理一次
        return
    if _events_table_ok:
        try:
            db.table('line_webhook_events').upsert({'event_id': eid}, on_conflict='event_id').execute()
        except Exception:
            _events_table_ok = False
            print('⚠️ 尚未執行 sql/010_line_webhook_events.sql，LINE 重送去重只在後端沒重啟時有效。')


def _send_reply(event, message):
    if event.get('replyToken') and message:
        line_request('reply', {'replyToken': event['replyToken'], 'messages': [message]})


def process_events(db, events):
    """逐則處理；一則出錯不影響其他則。回傳沒處理成功、需要 LINE 重送的則數。"""
    failed = 0
    for event in events:
        if not _claim_event(db, event):
            continue
        try:
            message = handle_event(db, event)
        except Exception as exc:
            print('LINE 事件處理失敗：', type(exc).__name__)  # 不印訊息內容，避免個資進日誌
            try:
                _send_reply(event, text_message(BUSY_TEXT))  # 有告知病患「請稍後再試」就不必重送
                _finish_event(db, event, True)
            except Exception:
                _finish_event(db, event, False)
                failed += 1
            continue
        try:
            _send_reply(event, message)
        except Exception as exc:
            # 動作已經完成（例如已取消掛號），只是回覆沒送到；不要重做一次。
            print('LINE 回覆失敗：', type(exc).__name__)
        _finish_event(db, event, True)
    return failed


def handle_event(db, event):
    """處理一則事件，回傳要回覆的 LINE 訊息（不用回覆就回傳 None）。"""
    source = event.get('source', {})
    # 不接受群組綁定，避免病患資訊出現在群組。
    if source.get('type') != 'user' or not source.get('userId'):
        return None
    uid = source['userId']
    if event.get('type') == 'unfollow':
        db.table('line_links').update({'enabled': False}).eq('line_user_id', uid).execute()
        return None
    msg = event.get('message', {})
    if event.get('type') != 'message' or msg.get('type') != 'text':
        return None
    text = msg.get('text', '').strip()
    if text.startswith('綁定 '):
        code = text.split(' ', 1)[1].strip().upper()
        if _too_many_fails(uid):
            return text_message('嘗試次數過多，請 10 分鐘後再試。')
        try:
            ok = db.rpc('consume_line_code', {'p_hash': hashlib.sha256(code.encode()).hexdigest(), 'p_user': uid}).execute().data
        except Exception as exc:
            if 'LINE_ALREADY_LINKED' not in str(exc):
                raise
            return text_message('這個 LINE 已綁定其他病患，請先解除原帳號綁定。')
        if not ok:
            _fails.append((time.time(), uid))
        return text_message('綁定成功！將收到掛號資訊與預約前一天提醒。' if ok else '綁定碼無效或已過期，請回病患端重新取得。')
    if text == '停止提醒':
        db.table('line_links').update({'enabled': False}).eq('line_user_id', uid).execute()
        return text_message('已停止提醒；重新取得綁定碼並綁定即可開啟。')
    if text == '開啟提醒':
        rows = db.table('line_links').update({'enabled': True}).eq('line_user_id', uid).execute().data
        return text_message('已開啟提醒。' if rows else '請先在病患端綁定帳號。')
    return handle_chat(db, uid, text)


# ===== 通知排程：跟著後端一起啟動，不用另外開 line_worker.py =====
_scheduler_started = False


def start_scheduler(db_getter, interval=60):
    """.env 設 LINE_SCHEDULER=off 可關閉（例如想改用 line_worker.py 獨立執行）。兩邊同時開也不會重複發送。"""
    global _scheduler_started
    if _scheduler_started or not os.getenv('LINE_CHANNEL_ACCESS_TOKEN'):
        return False
    if os.getenv('LINE_SCHEDULER', 'on').strip().lower() in ('off', '0', 'false'):
        return False
    _scheduler_started = True

    def loop():
        while True:
            try:
                db = db_getter()
                if db is not None:
                    run_jobs(db)
            except Exception as exc:
                print('LINE 排程失敗：', type(exc).__name__, '；請確認 SQL 與網路設定。')
            time.sleep(interval)

    threading.Thread(target=loop, daemon=True, name='line-scheduler').start()
    print('✅ LINE 通知排程已隨後端啟動（每分鐘檢查一次）')
    return True


# ===== LINE 聊天：查詢、取消、改期（只開放給已綁定的病患，不做問診與掛號）=====
# 對話邏輯沿用網頁版聊天助理（agent.py），這裡負責：確認是誰、把對話狀態存進 line_chat_state、
# 把助理的選項轉成 LINE 快速回覆按鈕。身分證、生日不會存進 line_chat_state（每一輪從病患資料重新帶入）。
CHAT_TTL_MINUTES = 30
MENU_QUICK = ['查詢掛號', '取消掛號', '改掛號時間']
MENU_TEXT = ('您好！我可以幫您：\n• 查詢掛號\n• 取消掛號\n• 改掛號時間\n\n'
             '要掛號或問診，請到診所網頁操作。症狀嚴重請直接就醫或撥打 119。')
UNBOUND_TEXT = '請先在病患端登入，按「綁定 LINE 通知」取得綁定碼，再把「綁定 代碼」傳給我，就能在這裡查詢、取消或改掛號。'
BUSY_TEXT = '抱歉，系統暫時忙碌，請稍後再試，或改用診所網頁操作。'
# (意圖, 比對字, 交給聊天助理的標準說法)；先比對取消，避免「取消改期」之類被當成別的意思
INTENTS = [('cancel', r'取消', '取消掛號'), ('reschedule', r'改期|改時間|換時間|改掛', '改掛號時間'),
           ('check', r'查詢|查一下|我的掛號|看診紀錄|掛號紀錄|什麼時候看', '查詢我的掛號')]
RESTART = re.compile(r'重新開始|重來|從頭|選單|^menu$|^你好$|^您好$|^hi$|^hello$', re.I)
chat_handler = None  # app.py 設定：(state, 文字, 病患資料) -> 聊天助理的回覆 dict


def set_chat_handler(fn):
    global chat_handler
    chat_handler = fn


def text_message(text, quick=None):
    message = {'type': 'text', 'text': text[:4900]}
    items = [{'type': 'action', 'action': {'type': 'message', 'label': q[:20], 'text': q}} for q in (quick or [])[:13]]
    if items:
        message['quickReply'] = {'items': items}
    return message


def _load_state(db, uid, now):
    rows = db.table('line_chat_state').select('state,updated_at').eq('line_user_id', uid).execute().data
    if not rows:
        return None
    try:
        updated = datetime.fromisoformat(str(rows[0]['updated_at']).replace('Z', '+00:00'))
    except ValueError:
        return None
    if now - updated > timedelta(minutes=CHAT_TTL_MINUTES):
        return None
    return rows[0]['state']


def _save_state(db, uid, state, now):
    if state is None:
        db.table('line_chat_state').delete().eq('line_user_id', uid).execute()
        return
    state = {k: v for k, v in state.items() if k != 'person'}  # 身分證、生日、手機不落地
    db.table('line_chat_state').upsert({'line_user_id': uid, 'state': state, 'updated_at': now.isoformat()},
                                       on_conflict='line_user_id').execute()


def handle_chat(db, uid, text, now=None):
    """回傳要回覆給病患的 LINE 訊息（dict）。"""
    now = now or datetime.now(timezone.utc)
    links = db.table('line_links').select('patient_id').eq('line_user_id', uid).execute().data
    if not links:
        return text_message(UNBOUND_TEXT)
    if chat_handler is None:
        return text_message(MENU_TEXT, MENU_QUICK)
    text = (text or '').strip()
    if RESTART.search(text):
        _save_state(db, uid, None, now)
        return text_message(MENU_TEXT, MENU_QUICK)
    state = _load_state(db, uid, now)
    if not state or state.get('step') in (None, 'start', 'done'):
        # 新的一輪：只接受查詢／取消／改期，其他（包含症狀）一律回選單，不進入問診
        intent = next((standard for _, pattern, standard in INTENTS if re.search(pattern, text)), None)
        if not intent:
            _save_state(db, uid, None, now)
            return text_message(MENU_TEXT, MENU_QUICK)
        text, state = intent, None
    rows = db.table('patients').select('name,id_number,birth_date,phone').eq('id', links[0]['patient_id']).execute().data
    if not rows:
        return text_message(UNBOUND_TEXT)
    result = chat_handler(state, text, rows[0])
    new_state = result.get('state') or {}
    finished = result.get('done') or new_state.get('step') in (None, 'start', 'done')
    _save_state(db, uid, None if finished else new_state, now)
    reply = (result.get('reply') or '').replace('要幫您掛號嗎？', '要掛號請到診所網頁操作。')
    quick = [q for q in (result.get('quick_replies') or []) if q not in ('我要掛號', '重新開始')]
    if finished:
        quick = [q for q in quick if q in MENU_QUICK or q == '查詢我的掛號'] or MENU_QUICK
    return text_message(reply, quick)


def _slot_ended(time_slot, now):
    """時段（例如「下午 03:00 - 05:00」）今天是否已經結束；看不懂的格式當作還沒結束。"""
    times = re.findall(r'(\d{1,2}):(\d{2})', time_slot or '')
    if not times:
        return False
    hour, minute = int(times[-1][0]), int(times[-1][1])
    if hour < 12 and ('下午' in time_slot or '晚上' in time_slot):
        hour += 12
    return (now.hour, now.minute) >= (hour, minute)


def run_jobs(db, now=None):
    """每分鐘呼叫；台灣時間 09:00 後建立明日提醒與今日提醒，佇列以原子租約取件。"""
    now = now or datetime.now(ZoneInfo('Asia/Taipei'))
    today = now.date().isoformat()
    tomorrow = (now + timedelta(days=1)).date().isoformat()
    if now.hour >= 9:
        # (前綴, 日期, 標題)：前一天的「明日門診提醒」＋當天早上的「今日門診提醒」
        for prefix, day, title in (('reminder', tomorrow, '明日門診提醒'), ('today', today, '今日門診提醒')):
            appts = db.table('appointments').select('id,patient_id,doctor,appointment_date,time_slot').eq('status', 'confirmed').eq('appointment_date', day).execute().data or []
            for a in appts:
                if prefix == 'today' and _slot_ended(a['time_slot'], now):
                    continue   # 時段已經過了就不提醒
                links = db.table('line_links').select('enabled').eq('patient_id', str(a['patient_id'])).execute().data
                if not links or not links[0]['enabled']:
                    continue
                key = f"{prefix}:{a['id']}:{a['appointment_date']}:{a['time_slot']}:{a['doctor']}"
                db.table('line_outbox').upsert({'patient_id': str(a['patient_id']), 'event_key': key,
                    'message': f"{title}\n日期：{day}\n時段：{a['time_slot']}\n醫師：{a['doctor']}"},
                    on_conflict='event_key', ignore_duplicates=True).execute()
    jobs = db.rpc('claim_line_messages').execute().data or []
    for job in jobs:
        try:
            links = db.table('line_links').select('line_user_id,enabled').eq('patient_id', job['patient_id']).execute().data
            if not links or not links[0]['enabled']:
                db.table('line_outbox').update({'status': 'skipped'}).eq('id', job['id']).execute()
                continue
            prefix = job['event_key'].split(':', 1)[0]
            if prefix in ('reminder', 'today'):
                # 改期／取消後不發送舊的提醒。
                a_id = job['event_key'].split(':')[1]
                rows = db.table('appointments').select('id,doctor,appointment_date,time_slot,status').eq('id', a_id).execute().data
                a = rows[0] if rows else None
                key = f"{prefix}:{a['id']}:{a['appointment_date']}:{a['time_slot']}:{a['doctor']}" if a else ''
                day = tomorrow if prefix == 'reminder' else today
                if (not a or a['status'] != 'confirmed' or key != job['event_key'] or a['appointment_date'] != day
                        or (prefix == 'today' and _slot_ended(a['time_slot'], now))):
                    db.table('line_outbox').update({'status': 'skipped'}).eq('id', job['id']).execute()
                    continue
            line_request('push', {'to': links[0]['line_user_id'], 'messages': [{'type': 'text', 'text': job['message']}]}, job['id'])
            db.table('line_outbox').update({'status': 'sent', 'sent_at': datetime.now(timezone.utc).isoformat(), 'last_error': None}).eq('id', job['id']).execute()
        except Exception as exc:
            # 不存 token、病患資訊或 HTTP 原始回應。
            db.table('line_outbox').update({'status': 'failed' if job['attempts'] >= 10 else 'pending',
                'available_at': (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                'last_error': type(exc).__name__}).eq('id', job['id']).execute()
