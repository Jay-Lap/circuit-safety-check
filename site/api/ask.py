# Solar Pro 4 질의 함수 (Vercel Python 서버리스)
# - 키는 Vercel 환경변수 SOLAR_API_KEY에만 둡니다. 브라우저로 나가지 않습니다.
# - 답변 근거는 data/boards.json 의 보드 사양입니다.
# - 모델은 Solar Pro 4 하나만 씁니다. 답은 @@설명/@@부품/@@배선/@@코드 구역 글로 받아 서버에서 나눕니다.

import json
import os
import re
import time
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


# ===== 배선 그림에 쓸 수 있는 보드 핀 (공식 핀 배열 기준 이름) =====
def _seq(prefix, nums):
    return [f'{prefix}{n}' for n in nums]


_UNO = _seq('D', range(14)) + _seq('A', range(6)) + ['5V', '3V3', 'VIN', 'GND', 'AREF', 'SDA', 'SCL']
_NANO = _seq('D', range(14)) + _seq('A', range(8)) + ['5V', '3V3', 'VIN', 'GND', 'AREF']
_NANO33 = _seq('D', range(14)) + _seq('A', range(8)) + ['3V3', 'VIN', 'GND', 'AREF']
_MEGA = _seq('D', range(54)) + _seq('A', range(16)) + ['5V', '3V3', 'VIN', 'GND', 'AREF', 'SDA', 'SCL']
_DUE = _seq('D', range(54)) + _seq('A', range(12)) + ['DAC0', 'DAC1', '5V', '3V3', 'VIN', 'GND']
_ESP32 = _seq('GPIO', [0, 2, 4, 5, 12, 13, 14, 15, 16, 17, 18, 19, 21, 22, 23, 25, 26, 27, 32, 33, 34, 35, 36, 39]) + ['3V3', '5V', 'GND', 'EN']
_NODEMCU = _seq('D', range(9)) + ['A0', 'RX', 'TX', '3V3', 'VIN', 'GND']
_PICO = _seq('GP', list(range(23)) + [26, 27, 28]) + ['3V3', 'VBUS', 'VSYS', 'GND']
_STM32 = _seq('PA', range(16)) + _seq('PB', range(16)) + ['PC13', '3V3', '5V', 'GND']
_TEENSY = _seq('D', range(24)) + ['3V3', 'VIN', 'GND']
_XIAO = _seq('D', range(11)) + ['3V3', '5V', 'GND']
_RPI = _seq('GPIO', range(2, 28)) + ['3V3', '5V', 'GND']

BOARD_PINS = {
    'arduino-uno-r3': _UNO,
    'arduino-uno-r4-wifi': _UNO,
    'arduino-nano': _NANO,
    'arduino-nano-every': _NANO,
    'arduino-nano-33-iot': _NANO33,
    'arduino-nano-33-ble-sense': _NANO33,
    'arduino-pro-micro-leonardo': _UNO,
    'arduino-mega-2560': _MEGA,
    'arduino-due': _DUE,
    'arduino-giga-r1-wifi': _DUE,
    'esp32': _ESP32,
    'esp8266-nodemcu': _NODEMCU,
    'raspberry-pi-pico': _PICO,
    'stm32-bluepill-nucleo': _STM32,
    'teensy-4': _TEENSY,
    'xiao-esp32s3': _XIAO,
    'xiao-nrf52840': _XIAO,
    'raspberry-pi-4b': _RPI,
    'raspberry-pi-5': _RPI,
}

POWER_PINS = {'5V', '3V3', 'VIN', 'VBUS', 'VSYS', '12V', 'VCC'}

# ===== 배선 그림에 쓸 수 있는 부품과 핀 이름 =====
# 카탈로그 사진이 있는 부품은 사진을 함께 보여 줍니다. 사진이 없는 부품은 상자로만 그립니다.
PART_PINS = {
    'red-led-5-mm': ['+', '-'],
    'green-led-5-mm': ['+', '-'],
    'yellow-led-5-mm': ['+', '-'],
    'tactile-pushbutton': ['1', '2'],
    '220-ohm-resistor': ['1', '2'],
    '10-kilohm-resistor': ['1', '2'],
    '10-kilohm-potentiometer': ['1', 'W', '2'],
    'light-dependent-resistor': ['1', '2'],
    'ntc-thermistor': ['1', '2'],
    'dht11-temperature-and-humidity-sensor': ['VCC', 'DATA', 'GND'],
    'hc-sr04-ultrasonic-sensor': ['VCC', 'TRIG', 'ECHO', 'GND'],
    'sg90-micro-servo': ['GND', 'VCC', 'SIG'],
    'piezo-buzzer': ['+', '-'],
    '9-v-battery': ['+', '-'],
    'pn2222a-npn-transistor': ['E', 'B', 'C'],
    'bc547-npn-transistor': ['E', 'B', 'C'],
    '1n4007-diode': ['A', 'K'],
    'l298n-motor-driver': ['IN1', 'IN2', 'IN3', 'IN4', 'ENA', 'ENB', '12V', 'GND', '5V', 'OUT1', 'OUT2', 'OUT3', 'OUT4'],
    '100-uf-electrolytic-capacitor': ['+', '-'],
    '16-x-2-i2c-character-lcd': ['GND', 'VCC', 'SDA', 'SCL'],
    '0-96-inch-i2c-oled': ['GND', 'VCC', 'SDA', 'SCL'],
    'ir-line-sensor-module': ['VCC', 'GND', 'OUT'],
    'dc-gear-motor': ['+', '-'],
    'battery-pack-6v': ['+', '-'],
}
EXTRA_PART_TITLES = {
    'ir-line-sensor-module': '적외선 라인 센서 모듈 (TCRT5000 등)',
    'dc-gear-motor': 'DC 기어 모터',
    'battery-pack-6v': '모터용 건전지 팩 (AA 4개, 6V)',
}
PIN_ALIASES = {'A': '+', 'ANODE': '+', 'K': '-', 'CATHODE': '-', 'VDD': 'VCC', 'SIGNAL': 'SIG', 'S': 'SIG', 'D0': 'OUT', 'DO': 'OUT'}
MAX_PARTS, MAX_WIRES = 8, 20


def part_title(pid):
    if pid in CATALOG_PARTS:
        return CATALOG_PARTS[pid]['title']
    return EXTRA_PART_TITLES.get(pid, pid)


def build_system_prompt(board):
    industrial = is_industrial(board)
    context = {
        'name': board.get('name'),
        'category': board.get('category'),
        'logicVoltage': board.get('logic_voltage'),
        'inputVoltage': board.get('input_voltage'),
        'analogIO': board.get('analog_io'),
        'interfaces': board.get('interfaces'),
        'cautions': board.get('cautions') or [],
    }
    pins = BOARD_PINS.get(board.get('id')) if not industrial else None

    lines = [
        '당신은 학생과 메이커를 돕는 전기·전자 회로 도우미입니다. 사용자가 고른 보드로 사용자가 만들고 싶은 것을 만들 수 있게 한국어로 답하세요.',
        '',
        '답변은 아래 형식을 그대로 지키세요. @@로 시작하는 구역 제목 줄은 글자 그대로 쓰고, JSON은 쓰지 마세요.',
        '@@설명',
        '(설명 글)',
    ]
    if pins:
        lines += [
            '@@부품',
            '(배선 그림에 넣을 부품. 한 줄에 하나씩 "이름 = 부품id")',
            '@@배선',
            '(한 줄에 연결 하나씩 "끝점 -> 끝점")',
        ]
    if not industrial:
        lines += ['@@코드', '(코드 블록 하나)']
    lines += [
        '',
        '설명 구역 규칙:',
        '- 사용자가 만들고 싶은 것만 말하고 부품을 적지 않았으면 되묻지 마세요. 그 목표에 꼭 필요한 기본 부품을 직접 골라 답하세요.',
        '- 설명의 첫 부분에 "필요한 부품:" 줄을 쓰고, 그 아래에 "- 부품 이름 x 수량" 형식으로 한 줄씩 적으세요.',
        '- 그다음 "연결 방법:" 아래에 연결을 짧게 설명하고, "주의할 점:" 아래에 전압이나 전류 주의를 짧게 적으세요.',
        '- 마크다운 굵은 글씨(**), 제목(#), 표는 쓰지 마세요.',
        '- 보드 사양에 없는 정확한 수치는 지어내지 말고 데이터시트 확인이 필요하다고 쓰세요. 일반적인 부품 구성과 원리는 자유롭게 설명하세요.',
        '- 220VAC 같은 고전압 배선은 다루지 말고 전문가 확인이 필요하다고만 쓰세요.',
        '- 사용자가 부품을 추가하거나 바꾸겠다고 하면, 앞선 답변의 회로와 코드를 그에 맞게 고쳐 전체를 다시 답하세요.',
        '- 설명의 마지막 줄은 "다른 부품을 추가하거나 바꾸고 싶으면 말씀해 주세요."로 끝내세요.',
    ]
    if not industrial:
        lines += ['- 담당자나 관리자 확인이 필요하다는 문구는 쓰지 마세요.']
    if pins:
        part_lines = [f'  {pid} : {part_title(pid)} / 핀: {", ".join(pp)}' for pid, pp in PART_PINS.items()]
        lines += [
            '',
            '부품 구역 규칙:',
            '- 이름은 R1, R2, LED1, BTN1, M1, S1 처럼 짧게 짓고, 같은 부품을 여러 개 쓰면 이름을 다르게 지으세요.',
            '- 부품id는 아래 목록에 있는 것만 쓰세요. 목록에 없는 부품은 그림에서 빼고 설명에만 적으세요.',
            '- 부품은 최대 8개입니다.',
            '사용 가능한 부품 (부품id : 이름 / 핀):',
        ] + part_lines + [
            '',
            '회로 설계 규칙 (꼭 지키세요):',
            '- LED에는 반드시 220Ω 저항을 직렬로 넣으세요. 예: D13 -> R1.1, R1.2 -> LED1.+, LED1.- -> GND',
            '- 버튼은 한쪽 다리를 입력 핀에, 다른 쪽 다리를 GND에 연결하고 코드에서 INPUT_PULLUP을 쓰세요 (눌렀을 때 LOW). 외부 저항은 쓰지 마세요.',
            '- 모터는 보드 핀에 바로 연결하지 말고 L298N을 거치세요. 모터 전원은 건전지 팩(battery-pack-6v)에서 받고, 건전지 -와 L298N GND와 보드 GND를 모두 이으세요.',
            '- 모든 부품의 모든 핀을 빠짐없이 연결하세요. 센서와 모듈은 VCC와 GND를 꼭 연결하세요.',
            '- 전원 핀(5V, 3V3)과 GND를 바로 잇거나, 보드 신호 핀을 전원이나 GND에 바로 잇지 마세요.',
            '- analogWrite는 PWM 핀(Uno 기준 D3, D5, D6, D9, D10, D11)에서만, analogRead는 A0~A5에서만 쓰세요.',
            '- D0, D1은 Serial 통신에 쓰이니 피하세요.',
            '',
            '배선 구역 규칙:',
            '- 끝점은 보드 핀 이름이나 "부품이름.핀" 입니다. 예: D9 -> R1.1, R1.2 -> LED1.+, LED1.- -> GND',
            '- 보드 핀 이름은 아래 목록에 있는 것만 쓰세요: ' + ', '.join(pins),
            '- 부품끼리 연결해도 됩니다 (예: R1.2 -> LED1.+). 전원과 GND 연결도 빠짐없이 쓰세요.',
            '- 연결은 최대 20개입니다.',
        ]
    if not industrial:
        lines += [
            '',
            '코드 구역 규칙:',
            '- ```cpp 로 시작하는 코드 블록 하나에 Arduino 스케치(C++) 전체를 쓰세요. 배선 구역의 핀과 같은 핀을 쓰세요.',
            '- 그대로 복사해 업로드하면 컴파일되는 완전한 코드를 쓰세요. 생략(...)하지 말고, 쓰는 함수와 변수는 모두 정의하세요.',
            '- 라이브러리가 필요하면 #include를 쓰고, 설명에 Arduino IDE에서 설치할 라이브러리 이름을 적으세요. 되도록 기본 라이브러리만 쓰세요.',
            '- 핀 번호는 코드 맨 위에 const int 로 모아 적으세요.',
            '- 코드 안에 한국어 주석을 짧게 다세요.',
        ]
    if industrial:
        lines += [
            '- 이 보드는 산업용 보드입니다. 코드와 배선 그림은 주지 마세요.',
            '- 설명에는 전원 차단과 잠금·표시(LOTO) 절차, 데이터시트 확인, 담당자 배선을 안내하세요. 배선 순서나 핀 연결을 직접 지시하지 마세요.',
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
            items.append({'role': m['role'], 'content': m['content'][:8000]})
    return items[-MAX_HISTORY:]


def call_solar(api_key, messages, timeout=55):
    url = os.environ.get('SOLAR_API_URL') or 'https://api.upstage.ai/v1/chat/completions'
    model = os.environ.get('SOLAR_MODEL') or 'solar-pro-4'
    payload = {
        'model': model,
        'temperature': 0.2,
        'max_tokens': 3000,
        'messages': messages,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {api_key}'},
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))


def clean_text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ''


def _norm_board_pin(token, pins):
    t = token.strip().upper().replace(' ', '')
    if t in pins:
        return t
    for cand in (('D' + t) if t.isdigit() else None, ('GPIO' + t) if t.isdigit() else None,
                 ('GP' + t) if t.isdigit() else None, t.replace('GPIO', 'GP'), t.replace('GP', 'GPIO', 1) if t.startswith('GP') and not t.startswith('GPIO') else None,
                 '3V3' if t in ('3.3V', '3V') else None, 'GND' if t in ('GROUND', 'G') else None):
        if cand and cand in pins:
            return cand
    return None


def _norm_part_pin(token, pid):
    allowed = PART_PINS[pid]
    t = token.strip().upper()
    if t in allowed:
        return t
    t = PIN_ALIASES.get(t, t)
    if t in allowed:
        return t
    # 저항처럼 방향이 없는 2핀 부품은 +/- 를 1/2로 받아 줍니다
    if allowed == ['1', '2'] and t in ('+', '-'):
        return '1' if t == '+' else '2'
    if allowed == ['+', '-'] and t in ('1', '2'):
        return '+' if t == '1' else '-'
    return None


def build_diagram(part_lines, wire_lines, board):
    """모델이 쓴 부품·배선 줄을 검사해 그림 정보로 바꿉니다. 맞지 않는 줄은 빼고, 쓸 연결이 없으면 None."""
    pins = BOARD_PINS.get(board.get('id'))
    if not pins or is_industrial(board):
        return None
    parts, order = {}, []
    for line in part_lines:
        m = re.match(r'^\s*[-*]?\s*([A-Za-z][A-Za-z0-9_]{0,11})\s*[=:]\s*([a-z0-9-]+)', line)
        if not m:
            continue
        key, pid = m.group(1).upper(), m.group(2).strip()
        if pid not in PART_PINS or key in parts or len(order) >= MAX_PARTS:
            continue
        parts[key] = pid
        order.append(key)

    def endpoint(token):
        token = token.strip().strip('`').strip()
        if '.' in token:
            key, pin = token.split('.', 1)
            key = key.strip().upper()
            if key in parts:
                p = _norm_part_pin(pin, parts[key])
                return {'type': 'part', 'key': key, 'pin': p} if p else None
            return None
        p = _norm_board_pin(token, pins)
        return {'type': 'board', 'pin': p} if p else None

    wires, skipped, seen = [], 0, set()
    board_links = []
    for line in wire_lines:
        line = re.sub(r'^\s*(?:[-*]|\d+[.)])\s+', '', line.strip())
        if not line:
            continue
        sides = re.split(r'\s*(?:->|→|—|<->|=>)\s*', line)
        if len(sides) < 2:
            skipped += 1
            continue
        ends = [endpoint(x) for x in sides]
        if any(e is None for e in ends):
            skipped += 1
            continue
        # "A -> B -> C" 처럼 이어 쓴 줄은 연결 여러 개로 나눕니다
        for x, y in zip(ends, ends[1:]):
            if x['type'] == 'board' and y['type'] == 'board':
                skipped += 1
                board_links.append([x['pin'], y['pin']])
                continue
            sig = tuple(sorted([json.dumps(x, sort_keys=True), json.dumps(y, sort_keys=True)]))
            if sig in seen or len(wires) >= MAX_WIRES:
                continue
            seen.add(sig)
            wires.append({'a': x, 'b': y})
    if not wires:
        return None
    used = {e['key'] for w in wires for e in (w['a'], w['b']) if e['type'] == 'part'}
    cb = CATALOG_BOARDS.get(BOARD_CATALOG_MAP.get(board.get('id')))
    return {
        'kind': 'schematic',
        'board': {'name': board.get('name'), 'image': cb['image'] if cb else None, 'pins': pins},
        'parts': [{'key': k, 'id': parts[k], 'title': part_title(parts[k]), 'pins': PART_PINS[parts[k]],
                   'image': CATALOG_PARTS[parts[k]]['image'] if parts[k] in CATALOG_PARTS else None}
                  for k in order if k in used],
        'wires': wires,
        'skipped': skipped,
        'all_parts': {k: parts[k] for k in order},
        'board_links': board_links,
    }


SECTION_RE = re.compile(r'^\s*@@\s*(설명|부품|배선|코드)\s*$', re.MULTILINE)


def strip_markdown(text):
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)
    text = re.sub(r'^\s*#{1,6}\s*', '', text, flags=re.MULTILINE)
    return text.strip()


def extract_code(text):
    m = re.search(r'```[a-zA-Z+]*\s*\n(.*?)```', text, re.DOTALL)
    if m:
        return m.group(1).strip()
    m = re.search(r'```[a-zA-Z+]*\s*\n(.*)$', text, re.DOTALL)  # 닫는 ``` 가 잘린 경우
    if m:
        return m.group(1).strip()
    return text.strip()


def _json_fallback(content):
    """예전 JSON 형식으로 답한 경우. JSON이 깨져 있으면 text와 code 값만 꺼냅니다."""
    text = content.strip()
    start, end = text.find('{'), text.rfind('}')
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            if isinstance(obj, dict):
                return (obj.get('text') if isinstance(obj.get('text'), str) else ''), (obj.get('code') if isinstance(obj.get('code'), str) else '')
        except ValueError:
            pass
    out = []
    for field in ('text', 'code'):
        m = re.search(r'"' + field + r'"\s*:\s*"((?:[^"\\]|\\.)*)"', text, re.DOTALL)
        val = ''
        if m:
            try:
                val = json.loads('"' + m.group(1) + '"')
            except ValueError:
                val = m.group(1)
        out.append(val)
    return out[0], out[1]


def parse_answer(content, board):
    """모델 출력(@@ 구역 형식)을 설명, 코드, 배선 그림으로 나눕니다."""
    industrial = is_industrial(board)
    sections = {}
    marks = list(SECTION_RE.finditer(content))
    if marks:
        for i, m in enumerate(marks):
            end = marks[i + 1].start() if i + 1 < len(marks) else len(content)
            sections.setdefault(m.group(1), content[m.end():end].strip('\n'))
        text = strip_markdown(sections.get('설명', ''))
        code = extract_code(sections['코드']) if sections.get('코드') else ''
        diagram = build_diagram(sections.get('부품', '').splitlines(), sections.get('배선', '').splitlines(), board)
    else:
        stripped = content.strip()
        if stripped.startswith('{') or '"text"' in stripped[:200]:
            text, code = _json_fallback(stripped)
        else:
            text, code = stripped, ''
            m = re.search(r'```[a-zA-Z+]*\s*\n.*?```', stripped, re.DOTALL)
            if m:
                code = extract_code(m.group(0))
                text = (stripped[:m.start()] + stripped[m.end():]).strip()
        text = strip_markdown(text)
        diagram = None
    if not text:
        text = '답변 형식을 읽지 못했습니다. 같은 질문을 한 번 더 보내 주세요.'
    if industrial:
        code, diagram = '', None
    code = code[:8000]
    code_warn = check_code(code, diagram, board)
    c_err, c_warn = check_circuit(diagram, code, board)
    # 코드 검사 중 잘림·핀 불일치는 고쳐야 하는 문제로 봅니다
    hard = [w for w in code_warn if '라이브러리' not in w]
    return {'text': text[:4000], 'code': code, 'diagram': diagram,
            'errors': c_err + hard, 'checks': c_err + hard + c_warn + [w for w in code_warn if w not in hard]}


_PIN_CALL_RE = re.compile(r'\b(?:pinMode|digitalWrite|digitalRead|analogRead|analogWrite|tone|noTone|attach|pulseIn|attachInterrupt\s*\(\s*digitalPinToInterrupt)\s*\(\s*([A-Za-z_]\w*|\d+)')


def check_code(code, diagram, board):
    """코드를 간단히 검사합니다. 컴파일을 대신하지는 못하고, 흔한 실수와 배선 그림과 다른 핀을 찾습니다."""
    if not code:
        return []
    warnings = []
    body = re.sub(r'//[^\n]*|/\*.*?\*/', '', code, flags=re.DOTALL)
    body_nostr = re.sub(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'', '""', body)
    if body_nostr.count('{') != body_nostr.count('}'):
        warnings.append('코드의 중괄호 { } 개수가 맞지 않습니다. 코드가 중간에 잘렸을 수 있습니다.')
    if body_nostr.count('(') != body_nostr.count(')'):
        warnings.append('코드의 괄호 ( ) 개수가 맞지 않습니다.')
    if not re.search(r'\bvoid\s+setup\s*\(', body) or not re.search(r'\bvoid\s+loop\s*\(', body):
        warnings.append('Arduino 스케치에 꼭 있어야 하는 setup() 또는 loop() 함수가 없습니다.')
    builtin = {'Servo.h', 'Wire.h', 'SPI.h', 'EEPROM.h', 'SoftwareSerial.h', 'Arduino.h', 'WiFi.h', 'math.h'}
    libs = [x for x in re.findall(r'#include\s*<([^>]+)>', body) if x.strip() not in builtin]
    if libs:
        warnings.append('이 코드는 라이브러리를 씁니다: ' + ', '.join(libs) + '. Arduino IDE 라이브러리 관리자에서 먼저 설치해 주세요.')
    pins = BOARD_PINS.get(board.get('id'))
    if not pins or not diagram:
        return warnings
    consts = {}
    for m in re.finditer(r'#define\s+([A-Za-z_]\w*)\s+(A?\d+)\b', body):
        consts[m.group(1)] = m.group(2)
    # const int A = 5, B = 6; 처럼 한 줄에 여러 개 쓴 것도 읽습니다
    for m in re.finditer(r'\b(?:const\s+)?(?:int|byte|uint8_t|short|long)\s+([^;(){}]+);', body):
        for part in m.group(1).split(','):
            kv = re.fullmatch(r'\s*([A-Za-z_]\w*)\s*=\s*(A?\d+)\s*', part)
            if kv:
                consts[kv.group(1)] = kv.group(2)
    used = set()
    for m in _PIN_CALL_RE.finditer(body):
        tok = m.group(1)
        val = consts.get(tok, tok)
        if re.fullmatch(r'A?\d+', val):
            p = _norm_board_pin(val, pins)
            if p:
                used.add(p)
    wired = {e['pin'] for w in diagram['wires'] for e in (w['a'], w['b'])
             if e['type'] == 'board' and e['pin'] not in POWER_PINS and e['pin'] not in ('GND', 'AREF', 'SDA', 'SCL', 'EN')}
    order = lambda p: pins.index(p) if p in pins else 999
    extra = sorted(used - wired, key=order)
    missing = sorted(wired - used, key=order)
    if used and extra:
        warnings.append('코드에서 쓰는 핀 ' + ', '.join(extra) + '이(가) 배선 그림에는 없습니다. 배선이나 코드를 맞춰 주세요.')
    if used and missing:
        warnings.append('배선 그림의 핀 ' + ', '.join(missing) + '을(를) 코드에서 찾지 못했습니다. 라이브러리 안에서 쓰는 핀이 아니라면 확인해 주세요.')
    return warnings


# ===== 회로 검사 (배선 그림 기준) =====
REQUIRED_PINS = {
    'red-led-5-mm': ['+', '-'], 'green-led-5-mm': ['+', '-'], 'yellow-led-5-mm': ['+', '-'],
    'tactile-pushbutton': ['1', '2'], '220-ohm-resistor': ['1', '2'], '10-kilohm-resistor': ['1', '2'],
    '10-kilohm-potentiometer': ['1', 'W', '2'], 'light-dependent-resistor': ['1', '2'], 'ntc-thermistor': ['1', '2'],
    'dht11-temperature-and-humidity-sensor': ['VCC', 'DATA', 'GND'], 'hc-sr04-ultrasonic-sensor': ['VCC', 'TRIG', 'ECHO', 'GND'],
    'sg90-micro-servo': ['GND', 'VCC', 'SIG'], 'piezo-buzzer': ['+', '-'], '9-v-battery': ['+', '-'],
    'pn2222a-npn-transistor': ['E', 'B', 'C'], 'bc547-npn-transistor': ['E', 'B', 'C'], '1n4007-diode': ['A', 'K'],
    '100-uf-electrolytic-capacitor': ['+', '-'], '16-x-2-i2c-character-lcd': ['GND', 'VCC', 'SDA', 'SCL'],
    '0-96-inch-i2c-oled': ['GND', 'VCC', 'SDA', 'SCL'], 'ir-line-sensor-module': ['VCC', 'GND', 'OUT'],
    'dc-gear-motor': ['+', '-'], 'battery-pack-6v': ['+', '-'], 'l298n-motor-driver': ['GND'],
}
RESISTIVE = {'220-ohm-resistor', '10-kilohm-resistor', '10-kilohm-potentiometer'}
SUPPLY_PART_PINS = {('battery-pack-6v', '+'), ('9-v-battery', '+')}
AVR_PWM = {
    'arduino-uno-r3': {3, 5, 6, 9, 10, 11}, 'arduino-nano': {3, 5, 6, 9, 10, 11},
    'arduino-nano-every': {3, 5, 6, 9, 10}, 'arduino-pro-micro-leonardo': {3, 5, 6, 9, 10, 11, 13},
    'arduino-mega-2560': set(range(2, 14)) | {44, 45, 46},
}


def _nets(diagram):
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    key = lambda e: ('B', e['pin']) if e['type'] == 'board' else ('P', e['key'], e['pin'])
    for w in diagram['wires']:
        a, b = find(key(w['a'])), find(key(w['b']))
        parent[a] = b
    groups = {}
    for k in list(parent):
        groups.setdefault(find(k), set()).add(k)
    net_of = {k: groups[find(k)] for k in parent}
    return net_of


def check_circuit(diagram, code, board):
    """배선 그림의 연결을 전기 규칙으로 검사합니다. (errors, warnings)"""
    errors, warnings = [], []
    if not diagram:
        return errors, warnings
    net_of = _nets(diagram)
    parts = {p['key']: p['id'] for p in diagram['parts']}
    # 그림에 안 나온 부품(연결이 하나도 없는 부품)도 확인할 수 있게 원래 부품 목록을 씁니다
    parts.update(diagram.get('all_parts') or {})
    pins = BOARD_PINS.get(board.get('id')) or []
    empty = set()
    net = lambda key, pin: net_of.get(('P', key, pin), empty)
    has_gnd = lambda n: ('B', 'GND') in n
    board_power = lambda n: [k[1] for k in n if k[0] == 'B' and k[1] in POWER_PINS]
    board_signal = lambda n: [k[1] for k in n if k[0] == 'B' and k[1] not in POWER_PINS and k[1] != 'GND']
    part_supply = lambda n: [k for k in n if k[0] == 'P' and (parts.get(k[1]), k[2]) in SUPPLY_PART_PINS]
    is_source = lambda n: bool(board_power(n) or part_supply(n))
    code_l = code or ''

    for a, b in diagram.get('board_links') or []:
        if 'GND' in (a, b) and ({a, b} & POWER_PINS):
            errors.append(f'{a}와 {b}를 바로 이으면 합선됩니다.')
        else:
            errors.append(f'보드 핀 {a}와 {b}를 바로 잇는 연결이 있습니다. 부품을 거쳐 연결해야 합니다.')

    # 1) 연결 안 된 핀
    for key, pid in parts.items():
        for pin in REQUIRED_PINS.get(pid, []):
            if not net(key, pin):
                errors.append(f'{key}({part_title(pid)})의 {pin} 핀이 연결되지 않았습니다.')

    # 2) 합선: 전원과 GND가 같은 연결, 서로 다른 전원끼리 연결, 보드 신호 핀끼리 연결
    seen = set()
    for n in net_of.values():
        fid = id(n)
        if fid in seen:
            continue
        seen.add(fid)
        pw = board_power(n)
        if has_gnd(n) and (pw or part_supply(n)):
            errors.append('전원(' + ', '.join(pw or ['건전지 +']) + ')과 GND가 바로 이어져 합선됩니다.')
        if len(set(pw)) > 1:
            errors.append('서로 다른 전원 핀(' + ', '.join(sorted(set(pw))) + ')이 이어져 있습니다.')
        sig = board_signal(n)
        if len(sig) > 1 and not {'SDA', 'SCL'} & set(sig):
            errors.append('보드 핀 ' + ', '.join(sig) + '이(가) 서로 바로 이어져 있습니다.')
        if sig and (has_gnd(n) or pw):
            errors.append(f'보드 핀 {sig[0]}이(가) 전원이나 GND에 바로 이어져 있습니다. 출력으로 쓰면 핀이 망가질 수 있습니다.')

    for key, pid in parts.items():
        # 3) LED 전류 제한 저항
        if 'led' in pid and net(key, '+') and net(key, '-'):
            around = net(key, '+') | net(key, '-')
            if not any(k[0] == 'P' and parts.get(k[1]) in RESISTIVE for k in around):
                errors.append(f'{key} LED에 직렬 저항(220Ω 정도)이 없습니다. LED나 보드 핀이 망가질 수 있습니다.')
        # 4) 버튼 입력의 풀업·풀다운
        if pid == 'tactile-pushbutton' and net(key, '1') and net(key, '2'):
            n1, n2 = net(key, '1'), net(key, '2')
            for sig_n, other in ((n1, n2), (n2, n1)):
                if not board_signal(sig_n):
                    continue
                if has_gnd(other):
                    if code_l and 'INPUT_PULLUP' not in code_l and not any(
                            k[0] == 'P' and parts.get(k[1]) in RESISTIVE and any(('B', p) in net(k[1], '2' if k[2] == '1' else '1') for p in POWER_PINS)
                            for k in sig_n):
                        errors.append(f'{key} 버튼이 GND 쪽에 연결돼 있으니 코드에서 pinMode(핀, INPUT_PULLUP)을 써야 합니다.')
                elif board_power(other):
                    pulldown = any(k[0] == 'P' and parts.get(k[1]) in ('10-kilohm-resistor', '220-ohm-resistor')
                                   and has_gnd(net(k[1], '2' if k[2] == '1' else '1')) for k in sig_n)
                    if not pulldown:
                        errors.append(f'{key} 버튼 입력 핀에 GND로 가는 풀다운 저항(10kΩ)이 없습니다. 버튼을 안 눌러도 값이 흔들립니다.')
                else:
                    errors.append(f'{key} 버튼의 다른 쪽 다리가 전원이나 GND에 연결되지 않았습니다.')
                break
        # 5) 모터를 보드 핀에 바로 연결
        if pid == 'dc-gear-motor':
            for pin in ('+', '-'):
                if board_signal(net(key, pin)) or board_power(net(key, pin)):
                    errors.append(f'{key} 모터가 보드에 바로 연결돼 있습니다. 모터는 L298N 같은 드라이버를 거쳐야 합니다.')
                    break
        # 6) 모듈 전원
        for vpin in ('VCC',):
            if vpin in REQUIRED_PINS.get(pid, []) and net(key, vpin) and not is_source(net(key, vpin)):
                errors.append(f'{key}의 VCC가 전원(5V 또는 3V3)에 연결되지 않았습니다.')
        if 'GND' in REQUIRED_PINS.get(pid, []) and net(key, 'GND') and not has_gnd(net(key, 'GND')):
            errors.append(f'{key}의 GND가 보드 GND와 이어지지 않았습니다.')
        # 7) 건전지와 보드의 GND 공통
        if pid in ('battery-pack-6v', '9-v-battery') and net(key, '-') and not has_gnd(net(key, '-')):
            errors.append(f'{key} 건전지의 -가 보드 GND와 이어지지 않았습니다. GND를 공통으로 묶어야 합니다.')
        # 8) 서보·모터를 보드 5V로 직접 구동
        if pid == 'l298n-motor-driver' and net(key, '12V') and board_power(net(key, '12V')):
            warnings.append(f'{key} 모터 전원(12V 단자)을 보드 5V에서 받고 있습니다. 모터는 따로 건전지로 전원을 주는 것이 안전합니다.')

    # 9) 3.3V 보드에 5V 신호
    if str(board.get('logic_voltage') or '').startswith('3.3'):
        for key, pid in parts.items():
            if pid == 'hc-sr04-ultrasonic-sensor' and board_signal(net(key, 'ECHO')) and any(
                    ('B', '5V') in net(key, 'VCC') or ('B', 'VIN') in net(key, 'VCC') for _ in [0]):
                warnings.append(f'{key} ECHO는 5V 신호입니다. 3.3V 보드에는 저항 분압(예: 1kΩ, 2kΩ)을 거쳐 연결하세요.')

    # 10) 코드: PWM 아닌 핀에 analogWrite, 디지털 핀에 analogRead
    pwm = AVR_PWM.get(board.get('id'))
    if code_l and pins:
        body = re.sub(r'//[^\n]*|/\*.*?\*/', '', code_l, flags=re.DOTALL)
        consts = {}
        for m in re.finditer(r'#define\s+([A-Za-z_]\w*)\s+(A?\d+)\b', body):
            consts[m.group(1)] = m.group(2)
        for m in re.finditer(r'\b(?:const\s+)?(?:int|byte|uint8_t|short|long)\s+([^;(){}]+);', body):
            for part in m.group(1).split(','):
                kv = re.fullmatch(r'\s*([A-Za-z_]\w*)\s*=\s*(A?\d+)\s*', part)
                if kv:
                    consts[kv.group(1)] = kv.group(2)
        if pwm:
            for m in re.finditer(r'analogWrite\s*\(\s*([A-Za-z_]\w*|\d+)', body):
                v = consts.get(m.group(1), m.group(1))
                if v.isdigit() and int(v) not in pwm:
                    errors.append(f'analogWrite는 PWM 핀({", ".join("D" + str(x) for x in sorted(pwm))})에서만 동작합니다. 지금은 D{v}를 쓰고 있습니다.')
            for m in re.finditer(r'analogRead\s*\(\s*([A-Za-z_]\w*|\d+)', body):
                v = consts.get(m.group(1), m.group(1))
                if v.isdigit() and int(v) < 14:
                    errors.append(f'analogRead는 아날로그 핀(A0~A5 등)에서 써야 합니다. 지금은 {v}번 핀을 읽고 있습니다.')
        if re.search(r'Serial\.begin', body):
            used01 = [p for p in ('D0', 'D1') if any(k == ('B', p) for n in net_of.values() for k in n)]
            if used01 and board.get('id', '').startswith('arduino-uno'):
                warnings.append('D0, D1은 USB 통신(Serial)과 같이 쓰는 핀입니다. 다른 핀으로 옮기는 것이 좋습니다.')

    def uniq(xs):
        out = []
        for x in xs:
            if x not in out:
                out.append(x)
        return out
    return uniq(errors), uniq(warnings)


def history_text(answer):
    """다음 질문 때 모델에게 다시 보낼 이전 답변 (같은 @@ 형식)."""
    out = ['@@설명', answer.get('text', '')]
    d = answer.get('diagram')
    if d and d.get('kind') == 'schematic':
        out.append('@@부품')
        out += [f"{p['key']} = {p['id']}" for p in d['parts']]
        out.append('@@배선')
        name = lambda e: e['pin'] if e['type'] == 'board' else f"{e['key']}.{e['pin']}"
        out += [f"{name(w['a'])} -> {name(w['b'])}" for w in d['wires']]
    if answer.get('code'):
        out += ['@@코드', '```cpp', answer['code'], '```']
    return '\n'.join(out)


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

        started = time.time()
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

        # 회로·코드 검사에서 문제가 나오면, 시간이 남을 때 한 번 더 고쳐 달라고 요청합니다
        elapsed = time.time() - started
        if answer.get('errors') and elapsed < 24:
            fix_msg = ('방금 답변을 검사했더니 아래 문제가 있습니다. 문제를 모두 고쳐서 같은 @@ 형식으로 전체 답변을 처음부터 다시 쓰세요. '
                       '설명, 부품, 배선, 코드가 서로 맞아야 합니다.\n- ' + '\n- '.join(answer['errors']))
            try:
                data2 = call_solar(api_key, messages + [{'role': 'assistant', 'content': content}, {'role': 'user', 'content': fix_msg}],
                                   timeout=max(5, 56 - elapsed))
                content2 = data2['choices'][0]['message']['content']
                if isinstance(content2, str) and content2.strip():
                    answer2 = parse_answer(content2, board)
                    if len(answer2.get('errors') or []) <= len(answer['errors']) and (answer2.get('diagram') or not answer.get('diagram')):
                        answer = answer2
                        answer['revised'] = True
            except Exception as err:  # 고치기 요청이 실패하면 첫 답을 그대로 씁니다
                print('Solar fix request failed:', err)

        answer.pop('errors', None)
        if answer.get('diagram'):
            answer['diagram'].pop('all_parts', None)
            answer['diagram'].pop('board_links', None)
        answer['boardName'] = board.get('name')
        answer['history'] = history_text(answer)
        return self._send(200, {'answer': answer})
