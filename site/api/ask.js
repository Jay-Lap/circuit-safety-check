// Solar Pro 4 질의 함수 (Vercel 서버리스)
// - 키는 Vercel 환경변수 SOLAR_API_KEY에만 둡니다. 브라우저로 나가지 않습니다.
// - 답변 근거는 data/boards.json, data/recipes.json 에 있는 내용으로 제한합니다.
// - 엔드포인트와 모델 이름은 환경변수로 받습니다. (확인 필요: Upstage 공식 문서 값으로 설정)

const boardsData = require('../data/boards.json');
const recipesData = require('../data/recipes.json');
const boardRecipesData = require('../data/recipes-boards.json');
const ALL_RECIPES = recipesData.recipes.concat(boardRecipesData.recipes);

const MAX_QUESTION_LENGTH = 300;
const RATE_LIMIT_PER_MINUTE = 10;
const requestLog = new Map(); // IP별 요청 횟수 (인스턴스 단위, 최선 노력)

function isRateLimited(ip) {
  const now = Date.now();
  const entry = requestLog.get(ip) || { count: 0, windowStart: now };
  if (now - entry.windowStart > 60 * 1000) {
    entry.count = 0;
    entry.windowStart = now;
  }
  entry.count += 1;
  requestLog.set(ip, entry);
  return entry.count > RATE_LIMIT_PER_MINUTE;
}

function buildSystemPrompt(board, recipes) {
  const context = {
    board: {
      name: board.name,
      logic: board.spec ? board.spec.logic : board.logic_voltage,
      pinCurrent: board.spec ? board.spec.pinCurrent : null,
      powerIn: board.spec ? board.spec.powerIn : board.input_voltage,
      cautions: board.cautions || []
    },
    recipes: recipes.map(r => ({
      title: r.title,
      voltage: r.voltage,
      current: r.current,
      parts: r.parts,
      wiring: r.wiring,
      code: r.code,
      cautions: r.cautions
    }))
  };

  return [
    '당신은 전기·전자 회로 점검 도우미입니다.',
    '아래 [참고 자료]에 있는 내용만 근거로 답하세요.',
    '참고 자료에 없는 내용은 추측하지 말고 "준비된 정보로는 답할 수 없습니다"라고 말하세요.',
    '220VAC 등 고전압과 관련된 내용은 자격을 갖춘 담당자 확인을 안내하세요.',
    '답변 형식: 1) 필요한 전압 2) 연결 순서 3) 코드(필요할 때만) 4) 주의할 점',
    '마지막 줄에는 "실제 배선 전 데이터시트를 확인하고, 최종 점검은 담당자가 해야 합니다."를 붙이세요.',
    '',
    '[참고 자료]',
    JSON.stringify(context, null, 2)
  ].join('\n');
}

module.exports = async function handler(req, res) {
  if (req.method !== 'POST') {
    return res.status(405).json({ error: '허용되지 않은 요청입니다.' });
  }

  const forwarded = req.headers['x-forwarded-for'];
  const ip = (forwarded ? String(forwarded).split(',')[0] : req.socket && req.socket.remoteAddress) || 'unknown';
  if (isRateLimited(ip)) {
    return res.status(429).json({ error: '요청이 많습니다. 잠시 후 다시 시도해 주세요.' });
  }

  const body = req.body || {};
  const boardId = body.boardId;
  const question = typeof body.question === 'string' ? body.question.trim() : '';

  if (!question) {
    return res.status(400).json({ error: '질문을 입력해 주세요.' });
  }
  if (question.length > MAX_QUESTION_LENGTH) {
    return res.status(400).json({ error: `질문은 ${MAX_QUESTION_LENGTH}자 이내로 입력해 주세요.` });
  }

  const board = boardsData.boards.find(b => b.id === boardId);
  if (!board) {
    return res.status(400).json({ error: '보드를 먼저 선택해 주세요.' });
  }

  const apiKey = process.env.SOLAR_API_KEY;
  if (!apiKey) {
    console.error('SOLAR_API_KEY is not set');
    return res.status(500).json({ error: '서버 설정이 아직 완료되지 않았습니다.' });
  }

  // 확인 필요: 아래 기본값은 Upstage 공식 문서로 검증 후 환경변수로 덮어쓰세요.
  const url = process.env.SOLAR_API_URL || 'https://api.upstage.ai/v1/chat/completions';
  const model = process.env.SOLAR_MODEL || 'solar-pro4';

  const recipes = ALL_RECIPES.filter(r => r.board_id === boardId);

  try {
    const upstream = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${apiKey}`
      },
      body: JSON.stringify({
        model,
        temperature: 0.2,
        messages: [
          { role: 'system', content: buildSystemPrompt(board, recipes) },
          { role: 'user', content: question }
        ]
      })
    });

    if (!upstream.ok) {
      console.error('Solar API error status:', upstream.status);
      return res.status(502).json({ error: 'AI 응답을 받지 못했습니다. 잠시 후 다시 시도해 주세요.' });
    }

    const data = await upstream.json();
    const answer = data && data.choices && data.choices[0] && data.choices[0].message
      ? data.choices[0].message.content
      : '';

    if (!answer) {
      return res.status(502).json({ error: 'AI 응답이 비어 있습니다.' });
    }
    return res.status(200).json({ answer });
  } catch (err) {
    console.error('Solar API request failed:', err && err.message);
    return res.status(502).json({ error: 'AI 서버에 연결하지 못했습니다.' });
  }
};
