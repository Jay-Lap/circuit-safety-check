#!/usr/bin/env python3
"""레시피의 Arduino 예시 코드를 보드별 PlatformIO 환경으로 컴파일합니다.

- 대상: code 필드에 setup() 함수가 있는 레시피 (아두이노 스케치 형식)
- 보드 환경: tools/pio_envs.json 에 있는 보드만 컴파일합니다. 없는 보드는 SKIP.
- 결과: 표준 출력과 GitHub Actions 요약(GITHUB_STEP_SUMMARY)에 PASS/FAIL/SKIP을 남깁니다.
- 하나라도 FAIL이면 종료 코드 1로 끝납니다.
"""
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = os.path.join(ROOT, 'site', 'data')


def load_recipes():
    out = []
    for name in ('recipes.json', 'recipes-boards.json'):
        with open(os.path.join(SITE, name), encoding='utf-8') as f:
            out.extend(json.load(f)['recipes'])
    return out


def build_one(recipe_id, code, env):
    proj = tempfile.mkdtemp(prefix='pio-' + recipe_id + '-')
    os.makedirs(os.path.join(proj, 'src'))
    with open(os.path.join(proj, 'src', 'main.cpp'), 'w', encoding='utf-8') as f:
        f.write(code)
    with open(os.path.join(proj, 'platformio.ini'), 'w', encoding='utf-8') as f:
        f.write(
            '[env:example]\n'
            f"platform = {env['platform']}\n"
            f"board = {env['board']}\n"
            f"framework = {env['framework']}\n"
            + (f"build_flags = {' '.join(env['build_flags'])}\n" if env.get('build_flags') else '')
        )
    proc = subprocess.run(
        ['pio', 'run', '-d', proj],
        capture_output=True, text=True
    )
    log = (proc.stdout or '') + (proc.stderr or '')
    return proc.returncode == 0, log


def main():
    with open(os.path.join(ROOT, 'tools', 'pio_envs.json'), encoding='utf-8') as f:
        envs = json.load(f)

    rows = []
    failed = False
    for r in load_recipes():
        code = r.get('code')
        if not code or not re.search(r'void\s+setup\s*\(', code):
            continue  # 아두이노 스케치가 아닌 예시(Linux 셸 등)는 여기서 다루지 않음
        rid, bid = r['id'], r['board_id']
        env = envs.get(bid)
        if not env:
            rows.append((rid, 'SKIP', 'PlatformIO 환경 없음'))
            continue
        ok, log = build_one(rid, code, env)
        if ok:
            rows.append((rid, 'PASS', ''))
        else:
            failed = True
            lines = log.strip().splitlines()
            errs = [l for l in lines if re.search(r'error|undefined reference|Error', l)]
            picked = (errs[:12] or lines[-15:]) + ['...'] + lines[-5:]
            tail = '\n'.join(picked)
            rows.append((rid, 'FAIL', tail))
        print(f'[{rows[-1][1]}] {rid}', flush=True)

    lines = ['| 레시피 | 결과 | 비고 |', '|---|---|---|']
    for rid, status, note in rows:
        short = note.replace('|', '\\|').replace('\n', ' ⏎ ')[:300]
        lines.append(f'| {rid} | {status} | {short} |')
    report = '\n'.join(lines) + '\n'
    print(report)

    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a', encoding='utf-8') as f:
            f.write('## 예시 코드 빌드 결과\n\n' + report)

    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
