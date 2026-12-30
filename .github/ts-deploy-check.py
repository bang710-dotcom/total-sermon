#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""설교앱 배포 전 검사 — 깨진 파일이 배포되지 않게 막는다 (2026-12-28)

사용:      python3 .github/ts-deploy-check.py [폴더]      (기본 = 지금 폴더. git 은 쓰지 않는다)
종료코드:  0 통과 · 1 깨진 파일 있음(「✗」 줄이 까닭) · 3 문법을 볼 도구(node·jsc)가 없음

이 파일 하나를 세 곳에서 쓴다. 규칙이 틀렸으면 여기만 고치면 된다(두 맥에는 저절로 내려간다).
  · 맥 자동 배포     ts-sync.sh       커밋하기 직전에, 커밋할 내용 안의 이 파일로
  · GitHub 배포      workflows/static.yml  사이트에 올리기 직전에
  · 손으로 하는 점검  Dropbox/total-sermon/tools/smoke.sh
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

JSC = '/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc'

# 없으면 앱이 제 일을 못 하는 파일
REQUIRED = (['index.html', 'sw.js', 'manifest.webmanifest', 'ill-index.json', 'illustrations.json',
             'illustrations-archive.json', 'bible/index.json', 'bible/nkrv-strong.json',
             'bible/strongs-lex.json', 'bible/strong-xref.json']
            + ['bible/b%02d.json' % n for n in range(1, 67)]
            + ['hwpx/templates/%s.hwpx' % n for n in ('manuscript', 'manuscript_b', 'card', 'ltc', 'dawn', 'plan')])

# 비어 있으면 안 되는 종류(메모·점 파일은 비어 있어도 앱과 상관없다)
APP_EXT = ('.html', '.js', '.css', '.json', '.webmanifest', '.hwpx', '.png', '.jpg', '.woff2', '.ttf')

# 만든 곳이 없어도 되는 이름 — 브라우저가 주는 함수와 CSS 함수(대문자가 섞인 것만)
BUILTIN = set('''
addEventListener cancelAnimationFrame cancelIdleCallback captureEvents clearInterval clearTimeout createImageBitmap
decodeURI decodeURIComponent dispatchEvent encodeURI encodeURIComponent fetchLater getComputedStyle getScreenDetails getSelection
importScripts isFinite isNaN matchMedia moveBy moveTo parseFloat parseInt postMessage queryLocalFonts queueMicrotask
releaseEvents removeEventListener reportError requestAnimationFrame requestIdleCallback resizeBy resizeTo scrollBy
scrollTo setInterval setTimeout showDirectoryPicker showOpenFilePicker showSaveFilePicker skipWaiting structuredClone
toString webkitCancelAnimationFrame webkitRequestAnimationFrame webkitResolveLocalFileSystemURL
rotateX rotateY rotateZ scaleX scaleY scaleZ skewX skewY translateX translateY translateZ'''.split())


class NoEngine(Exception):
    """자바스크립트 문법을 볼 도구가 없거나 고장"""


_PART = re.compile(r'<!--.*?-->|<style\b[^>]*>.*?</style\s*>|<script\b([^>]*)>([^<]*(?:<(?!/script)[^<]*)*)(</script\s*>|\Z)', re.S | re.I)


def scan_html(src):
    """→ (안에 쓴 스크립트 [(시작 줄, 속성, 본문)], 문제 [글])"""
    scripts, errs, rest, pos = [], [], [], 0
    for m in _PART.finditer(src):                               # 주석·스타일·스크립트를 앞에서부터 덜어 낸다
        if m.group(3):
            scripts.append((src.count('\n', 0, m.start(2)) + 1, m.group(1), m.group(2)))
        elif m.group(2) is not None:
            errs.append('%d줄에서 연 <script> 가 닫히지 않았습니다' % (src.count('\n', 0, m.start()) + 1))
        rest.append(src[pos:m.start()])
        pos = m.end()
    rest = ''.join(rest) + src[pos:]
    for m in re.finditer(r'</?style\b|</script\b', rest, re.I):   # 덜어 내고도 남았으면 짝이 없는 것이다
        errs.append('%s> 의 짝이 맞지 않습니다' % m.group(0))
        break
    if re.search(r'<html[\s>]', rest, re.I) and not re.search(r'</html\s*>\s*$', rest, re.I):
        errs.append('</html> 로 끝나지 않습니다(중간에 잘렸을 수 있음)')
    return scripts, errs


def _bare(src, name):
    """앞에 점이나 다른 글자가 붙지 않은 「name(」 의 첫 자리(없으면 -1)"""
    i = src.find(name + '(')
    while i > 0 and (src[i - 1].isalnum() or src[i - 1] in '_$.'):
        i = src.find(name + '(', i + 1)
    return i


def undefined_calls(src, others):
    """→ [(줄, 이름)] 부르기만 하고 파일 어디에도(함께 싣는 .js = others 에도) 만든 곳이나 다른 언급이 없는 함수(대문자가 섞인 이름만).
    나눠 고치는 중에 「부르는 줄」이 먼저 들어간 판을 막는다 — 2026년 6~11월에 24번 배포됐고 v767 은 앱이 켜지다 멈췄다."""
    words = set(re.findall(r'\b[a-z_]\w*\(?', src, re.A))
    names = {w[:-1] for w in words if w[-1] == '(' and w != w.lower()} - words - BUILTIN - set(re.findall(r'\w+', others, re.A))
    names = [n for n in names - set(re.findall(r'\bfunction\s+(\w+)', src, re.A)) if _bare(src, n) >= 0]
    if not names:
        return []
    code = re.sub(r'/\*.*?\*/|(?<=[\s;,{}()])//[^\n]*', lambda m: '\n' * m.group(0).count('\n'), src, flags=re.S)     # 주석은 뺀다
    out = []
    for n in names:
        i = _bare(code, n)
        if i >= 0 and not re.search(r'(?<![\w$.])%s\((?:[^()]|\([^()]*\))*\)\s*\{' % n, code):       # 객체·클래스 안에서 만든 것은 뺀다
            out.append((code.count('\n', 0, i) + 1, n))
    return sorted(out)


def swallowed_defs(src):
    """→ [(줄, 이름)] 줄 머리에서 만든 것(var·function)이 주석에 들어가 버렸는데 주석 밖에서는 그 이름을 쓰는 것(대문자가 섞인 이름만).
    문법은 맞아서 그대로 배포되고, 그 이름을 처음 쓰는 줄에서 스크립트가 멈춘다 — v810(2026-12-30)은 주석의 닫는 */ 가 빠져
    var POINT_CHANGE_RULE 이 주석에 먹혔고 앱이 빈 화면으로 켜졌다."""
    code = re.sub(r'/\*.*?\*/|(?<=[\s;,{}()])//[^\n]*', lambda m: '\n' * m.group(0).count('\n'), src, flags=re.S)     # 주석은 뺀다
    live = set(re.findall(r'\b(?:var|let|const|function)\s+([A-Za-z_$][\w$]*)', code, re.A))
    used = set(re.findall(r'[A-Za-z_$][\w$]*', code, re.A))
    out = set()
    for m in re.finditer(r'^(?:var\s+|(?:async\s+)?function\s+)([A-Za-z_$][\w$]*)', src, re.M | re.A):
        n = m.group(1)
        if n != n.lower() and n not in live and n in used:
            out.add((src.count('\n', 0, m.start()) + 1, n))
    return sorted(out)


# ── 자바스크립트 문법: 브라우저의 보통 스크립트로 읽히는지만 본다(실행하지 않는다) ──
_NODE = r'''
const fs = require('fs'), vm = require('vm'), out = [];
for (const f of process.argv.slice(1)) {
  try { new vm.Script(fs.readFileSync(f, 'utf8'), { filename: f }); out.push(null); }
  catch (e) { const m = /:(\d+)\n/.exec(String(e.stack || '')); out.push([m ? +m[1] : 0, String(e.message)]); }
}
process.stdout.write(JSON.stringify(out));
'''


def _by_node(files):
    r = subprocess.run(['node', '-e', _NODE] + files, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    return json.loads(r.stdout.decode('utf-8'))


def _by_jsc(files):
    out = []
    for p in files:
        r = subprocess.run([JSC, '-e', "checkSyntax('%s')" % p], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        t = r.stdout.decode('utf-8', 'replace').strip()
        m = re.search(re.escape(p) + r':(\d+)', t)
        out.append(None if r.returncode == 0 else [int(m.group(1)) if m else 0, t.split('\n')[0].replace('Exception: ', '')[:200]])
    return out


def js_errors(sources):
    """소스 목록 → 저마다 None(정상) 또는 [줄, 까닭]"""
    tmp = tempfile.mkdtemp(prefix='tsjs')
    try:
        files = []
        for s in list(sources) + ['1;', 'var 일부러틀림 = ;']:        # 끝의 둘은 도구가 멀쩡한지 보는 맞는 줄·틀린 줄
            files.append(os.path.join(tmp, '%d.js' % len(files)))
            with open(files[-1], 'w', encoding='utf-8', newline='') as f:
                f.write(s)
        for name, run in (('node', _by_node), (JSC, _by_jsc)):
            if shutil.which(name):
                try:
                    out = run(files)
                except (ValueError, OSError, subprocess.SubprocessError):
                    continue
                if len(out) == len(files) and out[-1] and not out[-2]:
                    return out[:-2]
        raise NoEngine()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _no_const(x):
    raise ValueError('브라우저가 읽지 못하는 값 ' + x)


def check(root):
    """→ (문제 [글], 확인한 것 [글], 문법을 봤는가)"""
    bad, ok, data, texts, njson = [], [], {}, {}, 0
    at = lambda p: os.path.join(root, p)

    miss = [f for f in REQUIRED if not os.path.isfile(at(f))]
    if miss:
        bad.append('꼭 있어야 할 파일이 없습니다: %s%s (일부러 없앴으면 .github/ts-deploy-check.py 의 REQUIRED 에서 빼십시오)'
                   % (', '.join(miss[:3]), ' 등 %d개' % len(miss) if len(miss) > 3 else ''))

    for d, ds, fs in os.walk(root):
        ds[:] = sorted(x for x in ds if x[0] not in '.[')       # .git·도구 폴더·[삭제] 는 앱이 아니다
        for f in sorted(fs):
            p = os.path.join(d, f)
            rel, ext = os.path.relpath(p, root), os.path.splitext(f)[1].lower()
            if ext not in APP_EXT or os.path.islink(p):
                continue
            with open(p, 'rb') as fh:
                raw = fh.read()
            if not raw:
                bad.append('%s 이(가) 비어 있습니다' % rel)
            elif ext in ('.json', '.webmanifest'):
                njson += 1
                try:
                    data[rel] = json.loads(raw, parse_constant=_no_const)
                except (ValueError, RecursionError) as e:
                    bad.append('%s 이(가) 깨졌습니다(JSON): %s' % (rel, str(e)[:120]))
            elif ext == '.hwpx':
                try:
                    with zipfile.ZipFile(p) as z:
                        broken = z.testzip()
                except Exception as e:                          # 압축이 상하면 zlib 등 여러 가지 오류가 난다
                    broken = str(e)
                if broken:
                    bad.append('%s 이(가) 깨졌습니다(한글 서식 파일): %s' % (rel, broken))
            elif ext in ('.html', '.js', '.css'):
                try:
                    s = raw.decode('utf-8')
                except UnicodeDecodeError as e:
                    bad.append('%s 의 글자가 깨졌습니다(%d번째 바이트)' % (rel, e.start))
                    continue
                texts[rel] = s
                m = re.search(r'^(?:<{7}|>{7})(?: |$)|\0', s, re.M)
                if m:
                    bad.append('%s %d줄에 %s 남아 있습니다' % (rel, s.count('\n', 0, m.start()) + 1,
                               '빈 바이트(0)가' if m.group(0) == '\0' else '두 맥의 변경이 부딪힌 표시(%s)가' % m.group(0).strip()))
    ok.append('JSON %d개' % njson)

    # 스크립트
    src = []
    for rel, s in texts.items():
        if rel.endswith('.js'):
            src.append((rel, 1, s))
        elif rel.endswith('.html'):
            scripts, errs = scan_html(s)
            bad += ['%s: %s' % (rel, e) for e in errs]
            for ln, attrs, body in scripts:
                t = re.search(r'''\btype\s*=\s*["']?([^"'\s>]*)''', attrs, re.I)
                if not re.search(r'\bsrc\s*=', attrs, re.I) and (not t or t.group(1).lower() in ('', 'text/javascript', 'application/javascript')):
                    src.append((rel, ln, body))
    main = texts.get('index.html', '')
    n = sum(1 for x in src if x[0] == 'index.html')
    ok.append('index.html 스크립트 %d개' % n)
    if main and not (n and main.lstrip('\ufeff\r\n\t ')[:14].lower() == '<!doctype html'):
        bad.append('index.html 의 앞부분이나 스크립트가 없습니다(잘렸을 수 있음)')
    engine = True
    try:
        for (rel, ln, _), e in zip(src, js_errors([x[2] for x in src])):
            if e:
                bad.append('%s %d줄%s 자바스크립트 문법이 깨졌습니다: %s' % (rel, ln + max(e[0] - 1, 0), ' 부근' if e[0] else '에서 시작하는 스크립트의', e[1]))
    except NoEngine:
        engine = False
    if not any(b.startswith('index.html') for b in bad):         # 잘렸거나 문법이 깨졌으면 그것부터 고칠 일이다
        calls = undefined_calls(main, '\n'.join(s for rel, s in texts.items() if rel.endswith('.js')))
        if calls:
            bad.append('index.html 이 아직 없는 함수를 부릅니다: %s%s — 만드는 중이면 곧 풀립니다. 실제로 있는 함수이거나 글 속의 이름이면, 주석에 그 이름을 괄호 없이 한 번 적으면 통과합니다'
                       % (', '.join('%s()(%d줄)' % (n, ln) for ln, n in calls[:4]), ' 외 %d개' % (len(calls) - 4) if len(calls) > 4 else ''))
        gone = swallowed_defs(main)
        if gone:
            bad.append('index.html 에서 만든 것이 주석에 들어가 버렸습니다: %s%s — 그 위 주석의 닫는 */ 가 빠졌는지 보십시오. 일부러 막아 둔 것이면 그 줄 머리에 // 를 붙이면 통과합니다'
                       % (', '.join('%s(%d줄)' % (n, ln) for ln, n in gone[:4]), ' 외 %d개' % (len(gone) - 4) if len(gone) > 4 else ''))

    # 버전 두 곳이 같은가
    a = re.findall(r"var APP_VER = '(v\d+)'", main)
    c = re.findall(r"var CACHE = 'tsa-(v\d+)'", texts.get('sw.js', ''))
    if len(a) == 1 and a == c:
        ok.append('버전 ' + a[0])
    else:
        bad.append('버전이 맞지 않습니다: index.html %s · sw.js %s' % ('/'.join(a) or '없음', '/'.join(c) or '없음'))

    # 서비스워커가 미리 받는 파일 — 하나라도 없으면 새 판이 기기에 깔리지 않는다
    m = re.search(r'var ASSETS\s*=\s*\[(.*?)\]', texts.get('sw.js', ''), re.S)
    for u in re.findall(r'''['"]([^'"]+)['"]''', m.group(1) if m else ''):
        if not re.search(r'[?#]|//|/$', u) and not os.path.isfile(at(u)):
            bad.append('sw.js 가 미리 받는 %s 이(가) 없습니다' % u)

    # 예화: 색인 ↔ 전문 조각 ↔ 원본. 조각은 이름에 든 해시로 기기에 굳으므로 내용과 이름이 맞아야 한다
    idx, full = data.get('ill-index.json'), data.get('illustrations.json')
    if isinstance(idx, dict) and isinstance(full, dict):
        total = 0
        for s in idx.get('shards') or []:
            f = s.get('file', '')
            if not os.path.isfile(at(f)):
                bad.append('예화 전문 조각 %s 이(가) 없습니다' % f)
            elif f in data:
                total += len(data[f])
                with open(at(f), 'rb') as fh:
                    if hashlib.sha1(fh.read()).hexdigest()[:8] not in f:
                        bad.append('예화 전문 조각 %s 의 내용이 이름과 다릅니다' % f)
        n, nfull = len(idx.get('items') or []), len(full.get('items') or [])
        if n and n == total == nfull:
            ok.append('예화 %d편' % n)
        elif not any('예화 전문 조각' in b or 'ill-story-' in b for b in bad):
            bad.append('예화 수가 서로 다릅니다: 색인 %d · 전문 조각 %d · 원본 %d' % (n, total, nfull))
    return bad, ok, engine


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else '.'
    try:
        bad, ok, engine = check(root)
    except Exception as e:                                      # 내용이 뜻밖의 모양이라 읽다가 멈춤 — 깨진 것으로 본다
        bad, ok, engine = ['검사하다가 멈췄습니다: %s: %s' % (type(e).__name__, e)], [], True
    if bad:
        for b in bad[:12]:
            print('✗ ' + b)
        if len(bad) > 12:
            print('✗ … 그 밖에 %d건' % (len(bad) - 12))
        return 1
    print(('✓ 배포 전 검사 통과 — ' if engine else '△ node·jsc 가 없어 문법은 못 봤습니다. 나머지는 통과 — ') + ' · '.join(ok))
    return 0 if engine else 3


if __name__ == '__main__':
    sys.exit(main())
