"""Deterministic format regression. Read an effective SLE research-goal/SKILL.md
from a trusted pinned checkout. No network, model invocation, research or writes.
Usage: python tests/check-goal-format.py /path/to/research-goal/SKILL.md [goal.txt]
The optional goal.txt contains the actual /goal payload, not the fence/title.
This validates format and runs a narrow terminal-condition regression lint,
not scientific merit, authorization, evaluator behavior or host acceptance.
"""
from pathlib import Path
import argparse
import re
import unittest


def utf16_crlf(text):
    return len(text.replace('\r\n', '\n').replace('\n', '\r\n').encode('utf-16-le')) // 2


def norm(text):
    return text.replace('\r\n', '\n')


def contract(source):
    """Extract current four-part contract. Unknown schema fails explicitly."""
    src = norm(source)
    blocks = re.findall(r'^```text\n([\s\S]*?)\n```$', src, re.M)
    blocks = [b for b in blocks if b.startswith('接收者任務：')]
    resources = re.findall(r'寫一句「(本 goal 不授權額外付費；[^」]+)」', src)
    if len(blocks) != 1 or len(resources) != 1:
        raise ValueError('Unknown/ambiguous source contract; review effective SLE before adapting test.')
    if '4000' not in src or '1200' not in src:
        raise ValueError('Current format limits not found; review effective SLE before adapting test.')
    return blocks[0], resources[0]


def validate(payload, fixed, resource, budget=4000):
    p = norm(payload)
    errs = []
    if not p.startswith('/goal '):
        errs.append('native prefix')
        return errs
    body = p[len('/goal '):]
    if utf16_crlf(body) > budget:
        errs.append('payload budget')
    if utf16_crlf(fixed) > 1200:
        errs.append('source fixed budget')
    if not body.endswith('\n' + fixed) or body.count(fixed) != 1:
        errs.append('fixed text/placement')
    if body.count(resource) != 1:
        errs.append('resource text')
    if any(l.startswith('/goal ') for l in body.splitlines()):
        errs.append('multiple native commands')
    return errs


def uses_terminal_contract(fixed):
    # Scope the regression to the contract that actually specifies four terminal states.
    return '逐題報終態（四種之一）' in fixed and 'goal_status: 已終止' in fixed


def terminal_condition_issues(payload, fixed):
    """Narrow lint for the 0.9.66-style sample and known historical failure phrases.

    Not a parser for all valid Goal phrasings or a SLE runtime admission check.
    An empty list does not prove semantic compliance or evaluator acceptance.
    """
    if not uses_terminal_contract(fixed):
        return []
    p = norm(payload)
    free = p[:-len(fixed)] if p.endswith(fixed) else p
    first = free.split('\n', 1)[0]
    issues = []
    if not ('終態' in first and '原始輸出' in first and ('查帳' in first or 'check_goal_ledger check' in first) and '終態總表' in first):
        issues.append('review terminal-output-only condition')
    if any(word in first for word in ('恢復順序', '核對工時', '工時核對', '工作時間', '讀交接檔', '凍結', '派席', '審查', 'LEDGER PASS', '完成前必須')):
        issues.append('review process requirement in condition')
    if any(word in free for word in ('無合格子題不得交付', '不因局部流程阻塞提前交付')):
        issues.append('legacy result-only exit restriction')
    if '完成前必須' in free:
        issues.append('review process as completion prerequisite')
    return issues


def run_tests(fixed, resource):
    # Synthetic fixed-topic sample; not a real research authorization or Goal.
    condition = ('/goal 題 1 依 sle:research-run 宣告終態，最後一回合貼查帳原始輸出與終態總表。'
                 if uses_terminal_contract(fixed) else '/goal 題 1：驗證指定解析命題並交付可核對證明。')
    head = condition + '\n背景：純文字回歸 fixture；不啟動研究。\n' + resource + '\n題 1：證明或給出反例。\n'
    sample = head + fixed

    class Regression(unittest.TestCase):
        def test_exact_current_contract(self):
            self.assertEqual(validate(sample, fixed, resource), [])

        def test_crlf_and_non_bmp(self):
            self.assertEqual(utf16_crlf('甲\n😀'), 5)
            self.assertEqual(utf16_crlf('甲\r\n😀'), 5)
            self.assertEqual(validate(sample.replace('\n', '\r\n'), fixed, resource), [])

        def test_4000_boundary(self):
            needed = 4000 - utf16_crlf(sample[len('/goal '):])
            self.assertGreaterEqual(needed, 0)
            payload = head + '甲' * needed + fixed
            # Maintain fixed block boundary, using a space-free pad before a line break.
            if needed >= 2:
                payload = head + '甲' * (needed - 2) + '\n' + fixed
            self.assertEqual(utf16_crlf(payload[len('/goal '):]), 4000)
            self.assertEqual(validate(payload, fixed, resource), [])
            self.assertIn('payload budget', validate(payload.replace('題 1：證明', '題 1：😀證明', 1), fixed, resource))

        def test_fixed_mutation(self):
            self.assertIn('fixed text/placement', validate(head + fixed.replace('接收者任務：', '接收者任務:', 1), fixed, resource))

        def test_missing_or_changed_resource(self):
            self.assertIn('resource text', validate(sample.replace(resource, '資源依情況'), fixed, resource))

        def test_fixed_extra_trailer(self):
            self.assertIn('fixed text/placement', validate(sample + '\n附註', fixed, resource))

        def test_double_command(self):
            self.assertIn('multiple native commands', validate(head + '/goal 替換\n' + fixed, fixed, resource))

        def test_non_native_not_falsely_accepted(self):
            self.assertIn('native prefix', validate(sample[len('/goal '):], fixed, resource))

        @unittest.skipUnless(uses_terminal_contract(fixed), 'effective legacy contract')
        def test_terminal_output_only_condition(self):
            self.assertEqual(terminal_condition_issues(sample, fixed), [])

        @unittest.skipUnless(uses_terminal_contract(fixed), 'effective legacy contract')
        def test_process_conditions_not_in_header(self):
            bad = sample.replace('宣告終態，', '宣告終態且恢復順序、工時核對及凍結均完成，', 1)
            self.assertIn('review process requirement in condition', terminal_condition_issues(bad, fixed))
            good = sample.replace('背景：', '背景：核對恢復順序與工時，作為執行指示。', 1)
            self.assertEqual(terminal_condition_issues(good, fixed), [])

        @unittest.skipUnless(uses_terminal_contract(fixed), 'effective legacy contract')
        def test_missing_terminal_summary(self):
            self.assertIn('review terminal-output-only condition', terminal_condition_issues(sample.replace('與終態總表', '', 1), fixed))

        @unittest.skipUnless(uses_terminal_contract(fixed), 'effective legacy contract')
        def test_legacy_exit_restrictions_even_in_background(self):
            for phrase in ('無合格子題不得交付', '不因局部流程阻塞提前交付'):
                self.assertIn('legacy result-only exit restriction', terminal_condition_issues(sample.replace('背景：', '背景：' + phrase + '。', 1), fixed))

        @unittest.skipUnless(uses_terminal_contract(fixed), 'effective legacy contract')
        def test_background_not_completion_prerequisite(self):
            self.assertIn('review process as completion prerequisite', terminal_condition_issues(sample.replace('背景：', '背景：完成前必須核對工時。', 1), fixed))

    return unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Regression))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('source', type=Path)
    p.add_argument('payload', type=Path, nargs='?')
    a = p.parse_args()
    fixed, resource = contract(a.source.read_text(encoding='utf-8'))
    print(f'fixed CRLF UTF-16={utf16_crlf(fixed)}, resource={utf16_crlf(resource)}')
    result = run_tests(fixed, resource)
    if a.payload:
        payload = a.payload.read_text(encoding='utf-8')
        errors = validate(payload, fixed, resource)
        print('payload:', 'PASS (format only)' if not errors else ', '.join(errors))
        issues = terminal_condition_issues(payload, fixed)
        if issues:
            print('terminal-condition lint (manual review):', ', '.join(issues))
        if errors:
            raise SystemExit(1)
    raise SystemExit(0 if result.wasSuccessful() else 1)
