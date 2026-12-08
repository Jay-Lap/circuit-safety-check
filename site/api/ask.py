# Solar Pro 4 질의 함수 (Vercel Python 서버리스)
# - 키는 Vercel 환경변수 SOLAR_API_KEY에만 둡니다. 브라우저로 나가지 않습니다.
# - 답변 근거는 data/boards.json 의 보드 사양입니다.
# - 모델은 설명, 코드, 배선 정보를 JSON 한 덩어리로 돌려줍니다. 서버가 형식을 검사한 뒤 보냅니다.

import json
import os
import re
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'data')


def load_json(name):
    with open(os.path.join(DATA_DIR, name), encoding='utf-8') as f:
        return json.load(f)


BOARDS = load_json('boards.json')['boards']

# 산업용 보드는 배선 그림과 코드를 주지 않고, 담당자 확인 안내만 합니다.
INDUSTRIAL_PATTERN = re.compile(r'Industrial|PLC|IIoT|Building|Automotive|Edge_Gateway|AGV|Robotics_IPC', re.IGNORECASE)


def is_industrial(board):
    return bool(INDUSTRIAL_PATTERN.search(board.get('category') or ''))


def build_system_prompt(board):
    industrial = is_industrial(board)
    context = {
        'board': {
            'name': board.get('name'),
            'category': board.get('category'),
            'logicVoltage': board.get('logic_voltage'),
            'inputVoltage': board.get('input_voltage'),
            'analogIO': board.get('analog_io'),
            'interfaces': board.get('interfaces'),
            'cautions': board.get('cautions') or [],
        },
        'industrial': industrial,
    }

    lines = [
        '당신은 전기·전자 회로 도우미입니다. 사용자가 고른 보드와 질문에 맞춰 한국어로 답하세요.',
        '답변은 반드시 아래 JSON 객체 하나만 출력하세요. JSON 앞뒤에 다른 글자를 붙이지 마세요.',
        '{',
        '  "text": "설명. 필요한 전압, 연결 순서, 주의할 점을 짧은 문장으로. 마크다운 기호 없이 줄바꿈으로 구분",',
        '  "code": "C 또는 C++ 코드 전체. 코드가 필요 없으면 빈 문자열",',
        '  "diagram": {"parts": [{"name": "부품 이름", "pins": ["부품 핀 이름"]}], "wires": [{"from": "보드 핀 이름", "to": "부품 핀 이름"}]} 또는 null',
        '}',
        '규칙:',
        '- 보드 핀 이름은 [보드 정보]의 analogIO, interfaces에 있는 이름만 쓰세요 (예: D2, A0, 5V, GND, 3V3). 없는 핀을 만들지 마세요.',
        '- 부품 핀 이름은 "버튼 한쪽 다리", "LED +", "LED -", "저항 한쪽" 처럼 짧게 쓰세요.',
        '- wires는 최대 12개입니다. 연결이 단순하면 적게 쓰세요.',
        '- 코드는 Arduino 스케치(C++) 또는 C/C++만 쓰세요. Python이나 셸 명령은 쓰지 마세요.',
        '- 220VAC 등 고전압, 제어반 내부 배선은 다루지 말고 자격을 갖춘 담당자 확인을 안내하세요.',
        '- 근거가 되는 사양에 없는 내용은 추측하지 말고 "준비된 정보로는 답할 수 없습니다"라고 text에 쓰세요.',
        '- 이전 대화가 있으면 그 맥락을 이어서 답하세요.',
        '- text의 마지막 줄에는 "실제 배선 전 데이터시트를 확인하고, 최종 점검은 담당자가 해야 합니다."를 붙이세요.',
    ]
    if industrial:
        lines += [
            '- 이 보드는 산업용 보드입니다. code는 빈 문자열, diagram은 null로 답하세요.',
            '- text에는 전원 차단과 잠금·표시(LOTO) 절차, 데이터시트 확인, 담당자 배선을 안내하세요. 배선 순서나 핀 연결을 직접 지시하지 마세요.',
        ]
    lines += ['', '[보드 정보]', json.dumps(context, ensure_ascii=False, indent=2)]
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
        'max_tokens': 1800,
        'messages': messages,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {api_key}'},
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=50) as resp:
        return json.loads(resp.read().decode('utf-8'))


DOCVISION_MODEL = 'solar-docvision'
MAX_IMAGE_CHARS = 6_000_000  # base64 문자열 기준 약 4.5MB


def describe_image(api_key, data_url):
    """업로드한 회로 사진을 글로 옮깁니다. Solar Pro 4는 이미지를 직접 받지 못하므로 먼저 이 단계를 거칩니다."""
    url = os.environ.get('SOLAR_API_URL') or 'https://api.upstage.ai/v1/chat/completions'
    payload = {
        'model': os.environ.get('SOLAR_VISION_MODEL') or DOCVISION_MODEL,
        'temperature': 0,
        'messages': [{
            'role': 'user',
            'content': [
                {'type': 'image_url', 'image_url': {'url': data_url}},
                {'type': 'text', 'text': '이 이미지는 전자회로 사진 또는 회로도입니다. 보이는 보드 이름, 부품 종류와 적힌 값, 선이 어느 핀에 연결되어 있는지를 한국어로 간단히 정리해 주세요. 보이지 않는 내용은 추측하지 마세요.'},
            ],
        }],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {api_key}'},
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=50) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    return data['choices'][0]['message']['content'].strip()[:3000]


def clean_text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ''


def clean_diagram(raw, industrial):
    """배선 그림 정보를 검사합니다. 형식이 맞지 않으면 None을 돌려줍니다."""
    if industrial or not isinstance(raw, dict):
        return None
    wires = []
    for w in (raw.get('wires') or [])[:12]:
        if not isinstance(w, dict):
            continue
        src, dst = clean_text(w.get('from'), 30), clean_text(w.get('to'), 30)
        if src and dst:
            wires.append({'from': src, 'to': dst})
    if not wires:
        return None
    parts = []
    for p in (raw.get('parts') or [])[:6]:
        if isinstance(p, dict) and clean_text(p.get('name'), 30):
            parts.append({'name': clean_text(p.get('name'), 30)})
    return {'parts': parts, 'wires': wires}


def parse_answer(content, industrial):
    """모델 출력에서 JSON 객체를 꺼냅니다. 실패하면 글 답변만 돌려줍니다."""
    text = content.strip()
    fenced = re.search(r'```(?:json)?\s*(\{.*\})\s*```', text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    start, end = text.find('{'), text.rfind('}')
    if start != -1 and end > start:
        text = text[start:end + 1]
    try:
        obj = json.loads(text)
    except ValueError:
        return {'text': content.strip(), 'code': '', 'diagram': None}
    if not isinstance(obj, dict):
        return {'text': content.strip(), 'code': '', 'diagram': None}
    code = obj.get('code') if isinstance(obj.get('code'), str) else ''
    if industrial:
        code = ''
    return {
        'text': clean_text(obj.get('text'), 4000) or content.strip(),
        'code': code.strip()[:6000],
        'diagram': clean_diagram(obj.get('diagram'), industrial),
    }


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

        image = body.get('image')
        image_failed = False
        if image is not None:
            if not (isinstance(image, str) and image.startswith('data:image/') and len(image) <= MAX_IMAGE_CHARS):
                return self._send(400, {'error': '이미지는 4.5MB 이하의 사진 파일만 올릴 수 있습니다.'})
            try:
                image_note = describe_image(api_key, image)
                question = f'[업로드한 회로 이미지 내용]\n{image_note}\n\n[질문]\n{question}'
            except Exception as err:
                # 사진을 읽지 못해도 질문만으로 답하고, 그 사실을 답변 앞에 밝힙니다.
                print('Image description failed:', err)
                image_failed = True

        system_prompt = build_system_prompt(board)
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
            content = data['choices'][0]['message']['content']
        except (KeyError, IndexError, TypeError):
            content = ''
        if not isinstance(content, str) or not content.strip():
            return self._send(502, {'error': 'AI 응답이 비어 있습니다.'})

        answer = parse_answer(content, is_industrial(board))
        answer['boardName'] = board.get('name')
        if image_failed:
            answer['text'] = '사진을 읽지 못해 질문만으로 답합니다. 사진 내용이 필요하면 더 선명한 사진으로 다시 올려 주세요.\n\n' + answer['text']
        return self._send(200, {'answer': answer})
