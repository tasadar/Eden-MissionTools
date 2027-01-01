"""Compact summaries for retained test artifacts."""
from pathlib import Path
import re
import xml.etree.ElementTree as ET

ERROR = re.compile(r'\berror\s+(?:[A-Z]+\d+|:)|\berror:|\b(?:failed|fatal|exception|traceback|ошибка|сбой)\b|'
                   r'\w+Exception:|\[FAIL\]|:line \d+|\.cs:\s*(?:строка|line)|^\s*(?:Expected|Actual):', re.I)


def errors(path):
    if path.suffix.lower() == '.trx':
        for case in ET.parse(path).findall('.//{*}UnitTestResult'):
            if case.get('outcome') == 'Passed':
                continue
            yield '', f"{case.get('outcome')} {case.get('testName')}", 0
            for tag in ('Message', 'StackTrace'):
                for line in (case.findtext(f'.//{{*}}{tag}') or '').splitlines():
                    yield '', line, 0
        return
    seen = set()
    with path.open(encoding='utf-8-sig', errors='replace') as stream:
        for index, line in enumerate(stream, 1):
            match = ERROR.search(line)
            if not match or line in seen or re.search(r'\b(?:failed|errors?|сбой)\s*[:=]\s*0\b', line, re.I):
                continue
            seen.add(line)
            yield f'{index} ', line, match.start()


def report(log, trx=None, code=0, phase='test', accepted=None, exact=None):
    """Report actual execution status separately from expected regression failures."""
    log = Path(log)
    try:
        cases = ET.parse(trx).findall('.//{*}UnitTestResult') if trx and trx.is_file() else []
    except ET.ParseError as error:
        print(f'Invalid TRX {trx}: {error}')
        trx, cases = None, []
    count = sum(r.get('outcome') == 'Passed' for r in cases)
    success = code == 0 and bool(cases) and count == len(cases)
    if exact and any(c.get('testName', '').split('(')[0] != exact for c in cases):
        print('Unexpected method in TRX. Expected', exact)
        success = False
    verdict = 'OK' if success else 'expected failure' if accepted else 'REVIEW'
    print(f'{phase} {verdict} | exit {code} | passed {count}/{len(cases)}')
    if exact:
        print('Method', exact)
    if log.exists():
        with log.open(encoding='utf-8-sig', errors='replace') as stream:
            timing = next((line.strip() for line in stream if 'Matched ' in line and 'Build ' in line), '')
        if timing:
            print(timing[:140])
    print(f'Log {log}')
    if trx:
        print(f'TRX {trx}')
    if not success:
        remaining = 2400
        for path in (trx, log):
            if path and path.is_file():
                for label, line, _ in errors(path):
                    text = label + line.rstrip()
                    text = text if len(text) <= 480 else text[:479] + '…'
                    if len(text) + 1 > remaining:
                        print('[more: Peek.ps1 errors]')
                        return success
                    print(text)
                    remaining -= len(text) + 1
    return success
