# Solar Pro 4 질의 함수 (Vercel Python 서버리스)
# - 키는 Vercel 환경변수 SOLAR_API_KEY에만 둡니다. 브라우저로 나가지 않습니다.
# - 답변 근거는 data/boards.json, data/recipes*.json 에 있는 내용으로 제한합니다.
# - 엔드포인트와 모델 이름은 환경변수로 받습니다. (확인 필요: Upstage 공식 문서 값으로 설정)

import json
import os
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'data')


def load_json(name):
    with open(os.path.join(DATA_DIR, name), encoding='utf-8') as f:
        return json.load(f)


BOARDS = load_json('boards.json')['boards']
ALL_RECIPES = load_json('recipes.json')['recipes'] + load_json('recipes-boards.json')['recipes']


def build_system_prompt(board, recipes):
    context = {
        'board': {
            'name': board.get('name'),
            'logic': board.get('logic_voltage'),
            'powerIn': board.get('input_voltage'),
            'cautions': board.get('cautions') or [],
        },
        'recipes': [
            {
                'title': r.get('title'),
                'voltage': r.get('voltage'),
                'current': r.get('current'),
                'parts': r.get('parts'),
                'wiring': r.get('wiring'),
                'code': r.get('code'),
                'cautions': r.get('cautions'),
            }
            for r in recipes
        ],
    }

    lines = [
        '당신은 전기·전자 회로 점검 도우미입니다.',
        '아래 [참고 자료]에 있는 내용만 근거로 답하세요.',
        '이전 대화가 있으면 그 맥락을 이어서 답하세요. 사용자가 추가로 물으면 앞의 연결과 코드를 바탕으로 수정해 주세요.',
        '참고 자료에 없는 내용은 추측하지 말고 "준비된 정보로는 답할 수 없습니다"라고 말하세요.',
        '220VAC 등 고전압과 관련된 내용은 자격을 갖춘 담당자 확인을 안내하세요.',
        '답변 형식: 1) 필요한 전압 2) 연결 순서 3) 코드(필요할 때만) 4) 주의할 점',
        '코드는 반드시 C 또는 C++로만 작성하세요. 아두이노는 스케치(C++), 라즈베리파이·파이코·비글본은 C/C++로 작성하고, Python이나 셸 명령은 쓰지 마세요.',
        '마지막 줄에는 "실제 배선 전 데이터시트를 확인하고, 최종 점검은 담당자가 해야 합니다."를 붙이세요.',
        '',
        '[참고 자료]',
        json.dumps(context, ensure_ascii=False, indent=2),
    ]
    return '\n'.join(lines)


MAX_HISTORY = 10  # 서버가 Solar에 보내는 최근 대화 메시지 수


def clean_history(raw):
    """클라이언트가 보낸 이전 대화를 검사합니다. user/assistant 문자열만 남기고 최근 것만 씁니다."""
    if not isinstance(raw, list):
        return []
    items = []
    for m in raw:
        if isinstance(m, dict) and m.get('role') in ('user', 'assistant') and isinstance(m.get('content'), str) and m['content'].strip():
            items.append({'role': m['role'], 'content': m['content']})
    return items[-MAX_HISTORY:]


def call_solar(api_key, messages):
    url = os.environ.get('SOLAR_API_URL') or 'https://api.upstage.ai/v1/chat/completions'
    model = os.environ.get('SOLAR_MODEL') or 'solar-pro-4'
    payload = {
        'model': model,
        'temperature': 0.2,
        'messages': messages,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {api_key}'},
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode('utf-8'))


class handler(BaseHTTPRequestHandler):
    def _send(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length) if length else b''
        try:
            body = json.loads(raw.decode('utf-8')) if raw else {}
        except (ValueError, UnicodeDecodeError):
            return self._send(400, {'error': '요청 형식이 올바르지 않습니다.'})

        board_id = body.get('boardId')
        raw_question = body.get('question')
        question = raw_question.strip() if isinstance(raw_question, str) else ''

        if not question:
            return self._send(400, {'error': '질문을 입력해 주세요.'})

        board = next((b for b in BOARDS if b.get('id') == board_id), None)
        if board is None:
            return self._send(400, {'error': '보드를 먼저 선택해 주세요.'})

        api_key = os.environ.get('SOLAR_API_KEY')
        if not api_key:
            print('SOLAR_API_KEY is not set')
            return self._send(500, {'error': '서버 설정이 아직 완료되지 않았습니다.'})

        recipes = [r for r in ALL_RECIPES if r.get('board_id') == board_id]
        system_prompt = build_system_prompt(board, recipes)
        history = clean_history(body.get('history'))
        messages = [{'role': 'system', 'content': system_prompt}] + history + [{'role': 'user', 'content': question}]

        try:
            data = call_solar(api_key, messages)
        except urllib.error.HTTPError as err:
            print('Solar API error status:', err.code)
            return self._send(502, {'error': 'AI 응답을 받지 못했습니다. 잠시 후 다시 시도해 주세요.'})
        except Exception as err:  # 네트워크 오류 등
            print('Solar API request failed:', err)
            return self._send(502, {'error': 'AI 서버에 연결하지 못했습니다.'})

        try:
            answer = data['choices'][0]['message']['content']
        except (KeyError, IndexError, TypeError):
            answer = ''
        if not answer:
            return self._send(502, {'error': 'AI 응답이 비어 있습니다.'})
        return self._send(200, {'answer': answer})
