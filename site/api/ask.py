# Solar Pro 4 질의 함수 (Vercel Python 서버리스)
# - 키는 Vercel 환경변수 SOLAR_API_KEY에만 둡니다. 브라우저로 나가지 않습니다.
# - 답변 근거는 data/boards.json 의 보드 사양입니다.
# - 모델은 Solar Pro 4 하나만 씁니다. 설명, 코드, 배선 정보를 JSON 한 덩어리로 돌려줍니다.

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
CATALOG = load_json('catalog.json')
CATALOG_BOARDS = {b['id']: b for b in CATALOG['boards']}
CATALOG_PARTS = {c['id']: c for c in CATALOG['components']}

# 서비스 보드 id → 카탈로그(이미지·핀 좌표) 보드 id. 여기 없는 보드는 배선 그림을 만들지 않습니다.
BOARD_CATALOG_MAP = {
    'arduino-uno-r3': 'arduino-uno-r3',
    'arduino-nano': 'arduino-nano-classic',
    'esp32': 'esp32-wroom-32-devkit',
    'esp8266-nodemcu': 'esp8266-nodemcu',
    'raspberry-pi-pico': 'raspberry-pi-pico',
    'xiao-esp32s3': 'seeed-xiao-esp32s3',
    'stm32-bluepill-nucleo': 'stm32f103-blue-pill',
    'teensy-4': 'teensy-4-0',
    'raspberry-pi-4b': 'raspberry-pi-4-model-b',
    'raspberry-pi-5': 'raspberry-pi-5',
}


def named_pins(catalog_board):
    """이름이 붙은 핀만 돌려줍니다. 이름이 없는 핀(H1.1 등)은 배선에 쓰지 않습니다."""
    return {c['name']: c for c in catalog_board['contacts'] if c.get('name')}


def part_pin_names(part):
    return [c['id'] for c in part['contacts']]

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
        '- 220VAC 등 고전압 배선은 다루지 말고, 전문가 확인이 필요하다고만 짧게 안내하세요.',
        '- 보드 사양([보드 정보])에 없는 수치(전압, 전류 등)는 추측하지 말고 데이터시트 확인이 필요하다고 쓰세요. 일반적인 부품 구성과 회로 설명은 자유롭게 답하세요. 회로도에는 [사용 가능한 부품]에 있는 부품만 쓰고, 목록에 없는 부품은 text에서 따로 설명하세요.',
        '- 이전 대화가 있으면 그 맥락을 이어서 답하세요.',
        '- text의 마지막 줄에는 "실제 배선 전에는 부품 데이터시트를 확인해 주세요."를 붙이세요.',
    ]
    if not industrial:
        lines += ['- 담당자나 관리자 확인이 필요하다는 문구는 쓰지 마세요.']
    if industrial:
        lines += [
            '- 이 보드는 산업용 보드입니다. code는 빈 문자열, diagram은 null로 답하세요.',
            '- text에는 전원 차단과 잠금·표시(LOTO) 절차, 데이터시트 확인, 담당자 배선을 안내하세요. 배선 순서나 핀 연결을 직접 지시하지 마세요.',
        ]
    cb = CATALOG_BOARDS.get(BOARD_CATALOG_MAP.get(board.get('id')))
    pins = named_pins(cb) if cb else {}
    if pins and not industrial:
        lines += [
            '- 배선 그림을 만들 수 있습니다. diagram 형식:',
            '  {"parts":[{"key":"p1","id":"부품 id"}], "wires":[{"from":"보드 핀 이름","part":"p1","pin":"부품 핀 이름"}]}',
            '- parts.id는 [사용 가능한 부품]의 id만 쓰세요. wires.from은 [보드 핀]에 있는 이름만, pin은 그 부품의 pins에 있는 이름만 쓰세요.',
            '- 필요한 부품만 쓰고, parts는 최대 6개, wires는 최대 12개입니다.',
            '- 그림을 만들 수 없으면 diagram은 null로 답하세요.',
            '- 사용자가 만들고 싶은 것만 말하고 부품을 적지 않았다면, 되묻지 말고 그 목표에 꼭 필요한 기본 부품을 골라 답하세요.',
            '- 그런 경우 text 앞부분에 "필요한 부품"을 줄마다 하나씩 적고(부품 이름과 수량), 연결 방법을 짧게 설명하세요. diagram에는 그 부품들로 만든 회로를 넣고, code에는 그 회로를 동작시키는 코드를 넣으세요.',
            '- text 끝에는 "다른 부품을 추가하거나 바꾸고 싶으면 말씀해 주세요."를 붙이세요.',
            '- 사용자가 부품을 추가하거나 바꾸겠다고 하면 앞선 대화의 회로와 코드를 그 부품에 맞게 고쳐서 전체를 다시 답하세요.',
            '- 회로도, 배선도, 그림을 달라는 요청에는 diagram을 null로 두지 말고 현재 회로를 그리세요.',
            '- text를 이전 답변과 같은 문장으로 반복하지 마세요.',
        ]
        context['board_pins'] = sorted(pins.keys())
        context['parts'] = [{'id': k, 'name': v['title'], 'pins': part_pin_names(v)} for k, v in CATALOG_PARTS.items()]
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


def clean_text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ''


def clean_diagram(raw, board):
    """배선 그림 정보를 카탈로그와 맞춰 검사합니다. 맞지 않으면 None을 돌려줍니다."""
    cb = CATALOG_BOARDS.get(BOARD_CATALOG_MAP.get(board.get('id')))
    if not cb or is_industrial(board) or not isinstance(raw, dict):
        return None
    pins = named_pins(cb)
    parts_raw = raw.get('parts') if isinstance(raw.get('parts'), list) else []
    wires_raw = raw.get('wires') if isinstance(raw.get('wires'), list) else []
    parts = []
    keys = {}
    for p in parts_raw[:6]:
        if not isinstance(p, dict):
            continue
        key, pid = clean_text(p.get('key'), 12), clean_text(p.get('id'), 80)
        if not key or key in keys or pid not in CATALOG_PARTS:
            continue
        keys[key] = CATALOG_PARTS[pid]
        parts.append({'key': key, 'part': CATALOG_PARTS[pid]})
    wires = []
    for w in wires_raw[:12]:
        if not isinstance(w, dict):
            continue
        src, key, pin = clean_text(w.get('from'), 30), clean_text(w.get('part'), 12), clean_text(w.get('pin'), 30)
        if src not in pins or key not in keys:
            continue
        part_contacts = {c['id']: c for c in keys[key]['contacts']}
        if pin not in part_contacts:
            continue
        wires.append({'from': pins[src], 'to': {'key': key, 'contact': part_contacts[pin]}})
    if not wires:
        return None
    return {
        'kind': 'catalog',
        'board': {'image': cb['image'], 'width': cb['width'], 'height': cb['height']},
        'parts': [{'key': p['key'], 'image': p['part']['image'], 'width': p['part']['width'], 'height': p['part']['height'],
                   'title': p['part']['title'], 'contacts': p['part']['contacts']} for p in parts if any(w['to']['key'] == p['key'] for w in wires)],
        'wires': wires,
    }


def parse_answer(content, board):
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
    industrial = is_industrial(board)
    code = obj.get('code') if isinstance(obj.get('code'), str) else ''
    if industrial:
        code = ''
    return {
        'text': clean_text(obj.get('text'), 4000) or content.strip(),
        'code': code.strip()[:6000],
        'diagram': clean_diagram(obj.get('diagram'), board),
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

        answer = parse_answer(content, board)
        answer['boardName'] = board.get('name')
        return self._send(200, {'answer': answer})
