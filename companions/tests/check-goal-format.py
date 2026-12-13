"""以有效版本的 research-goal/SKILL.md 核對純文字 Goal，不呼叫宿主或研究服務。

python companions/tests/check-goal-format.py <SKILL.md>
python companions/tests/check-goal-format.py <SKILL.md> --mode trust --natural --print-fixed
python companions/tests/check-goal-format.py <SKILL.md> <goal.txt> --mode guarded

檔案只含 /goal 指令與正文。長度、固定文字及已知錯用可以核對，不能證明任務已獲授權或宿主已接受。
"""
from pathlib import Path
import argparse
import re
import unittest


def utf16_crlf(text: str) -> int:
    return len(text.replace('\r\n', '\n').replace('\n', '\r\n').encode('utf-16-le')) // 2


def norm(text: str) -> str:
    return text.replace('\r\n', '\n')


def contract(source: str, mode: str = 'guarded', *, natural: bool = False) -> tuple[str, str]:
    """相容性由呼叫者確認，缺省保留原先的接收與驗長契約。"""
    src = norm(source)
    blocks = re.findall(r'^```(text|goal-template)\n(接收者任務：.*?)\n```$', src, re.M | re.S)
    resources = re.findall(r'寫一句「(本 goal 不授權額外付費；[^」]+)」', src)
    if len(blocks) != 1 or len(resources) != 1 or '4000' not in src or '1200' not in src:
        raise ValueError('無法辨識唯一有效的固定段、長度限制與資源句')
    tag, fixed = blocks[0]
    if mode not in ('guarded', 'trust'):
        raise ValueError('未知治理模式')
    if tag == 'goal-template':
        first, second, common = fixed.split('\n', 2)
        if not (first.startswith('接收者任務：guarded。') and second.startswith('接收者任務：trust。')
                and common.strip() and '接收者任務：' not in common):
            raise ValueError('治理模式和共用段格式不符')
        fixed = (first if mode == 'guarded' else second) + '\n' + common
    elif mode == 'trust' or fixed.count('接收者任務：') != 1 or '接收者任務：trust。' in fixed:
        raise ValueError('單段舊版不支援指定的治理模式')
    if natural:
        blocks = re.findall(r'^```trust-goal\n(接收者任務：trust。.*?)\n```$', src, re.M | re.S)
        if mode != 'trust' or len(blocks) != 1 or blocks[0].count('接收者任務：') != 1:
            raise ValueError('自然交付只適用於已確認相容的新 Trust 任務')
        fixed = blocks[0]
    return fixed, resources[0]


def validate(payload: str, fixed: str, resource: str, budget: int = 4000) -> list[str]:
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
    if body.count('接收者任務：') != 1:
        errs.append('multiple recipient instructions')
    if body.count(resource) != 1:
        errs.append('resource text')
    if any(l.startswith('/goal ') for l in body.splitlines()):
        errs.append('multiple native commands')
    return errs


def uses_terminal_contract(fixed: str) -> bool:
    # 歷史單段可能早於四終態契約。
    return '逐題報終態（四種之一）' in fixed and 'goal_status: 已終止' in fixed


def terminal_condition_issues(payload: str, fixed: str) -> list[str]:
    """只檢查可辨識的錯用，不替代實際評估器或審查。"""
    legacy = uses_terminal_contract(fixed)
    if not legacy and not fixed.startswith('接收者任務：trust。'):
        return []
    p = norm(payload)
    free = p[:-len(fixed)] if p.endswith(fixed) else p
    first = free.split('\n', 1)[0]
    issues = []
    trust = fixed.startswith('接收者任務：trust。')
    checks = '查帳' in first or 'check_goal_ledger' in first
    if trust:
        verified = '原件與處置清單' in first and not checks
    else:
        verified = '原始輸出' in first and checks and '原件與處置清單' not in first
    if not legacy and checks:
        issues.append('review incompatible ledger requirement')
    if legacy and not ('終態' in first and verified and '終態總表' in first):
        issues.append('review terminal-output-only condition')
    if legacy and any(word in first for word in ('恢復順序', '核對工時', '工時核對', '工作時間', '讀交接檔', '凍結', '派席', '審查', 'LEDGER PASS', '完成前必須')):
        issues.append('review process requirement in condition')
    if not legacy and re.search(r'(?:恢復順序|工時核對|核對工時)(?:均|須|必須)?完成|(?:完成前必須|必須先)(?:恢復|核對工時)', first):
        issues.append('review process requirement in condition')
    if any(word in free for word in ('無合格子題不得交付', '不因局部流程阻塞提前交付')):
        issues.append('legacy result-only exit restriction')
    if '完成前必須' in free:
        issues.append('review process as completion prerequisite')
    return issues


def run_tests(fixed: str, resource: str, source: str, natural: bool = False) -> unittest.TestResult:
    # 只測合成文字，不啟動研究。
    trust = fixed.startswith('接收者任務：trust。')
    evidence = '原件與處置清單' if trust else '查帳原始輸出'
    condition = (f'/goal 題 1 依 sle:research-run 宣告終態，最後一回合貼{evidence}與終態總表。'
                 if uses_terminal_contract(fixed) else '/goal 題 1：驗證指定解析命題並交付可核對證明。')
    if natural:
        condition = '/goal 題 1 說明終態、依據與限制，交代整體完成程度。'
    head = condition + '\n背景：純文字回歸 fixture；不啟動研究。\n' + resource + '\n題 1：證明或給出反例。\n'
    sample = head + fixed

    class Regression(unittest.TestCase):
        def test_exact_current_contract(self) -> None:
            self.assertEqual(validate(sample, fixed, resource), [])

        def test_exclusive_recipient(self) -> None:
            bad = head + '接收者任務：另一模式\n' + fixed
            self.assertIn('multiple recipient instructions', validate(bad, fixed, resource))

        @unittest.skipUnless(uses_terminal_contract(fixed), '舊版沒有終態契約')
        def test_wrong_evidence_in_header(self) -> None:
            other = '查帳原始輸出' if trust else '原件與處置清單'
            for text in (other, evidence + '與' + other):
                self.assertIn('review terminal-output-only condition',
                              terminal_condition_issues(sample.replace(evidence, text, 1), fixed))

        @unittest.skipUnless(fixed.startswith(('接收者任務：guarded。', '接收者任務：trust。')), '單段舊版')
        def test_shared_method_and_mode(self) -> None:
            if natural:
                self.assertTrue(trust)
                self.assertIn('自然交付', fixed)
                self.assertFalse(terminal_condition_issues(sample, fixed))
                for bad in ('完成前必須查帳', '工時核對須完成', '恢復順序完成', '無合格子題不得交付'):
                    self.assertTrue(terminal_condition_issues(sample.replace(condition, '/goal 題 1 ' + bad), fixed))
                self.assertNotRegex(fixed, r'六欄|終態總表|題 N 結果|最後一回合|查帳|check_goal_ledger')
                for word in ('sle:rigor', 'sle:research-run', '獨立審查', '漂移', '終驗'):
                    self.assertIn(word, fixed)
                with self.assertRaises(ValueError):
                    contract(source, 'guarded', natural=True)
                legacy, _ = contract(source, 'trust')
                self.assertIn('fixed text/placement', validate(head + legacy, fixed, resource))
                self.assertIn('fixed text/placement', validate(sample, legacy, resource))
                return
            self.assertTrue(uses_terminal_contract(fixed))
            self.assertEqual(re.findall(r'^([1-6])\. ', fixed, re.M), list('123456'))
            for word in ('sle:rigor', 'sle:research-run', 'muse', 'review', 'drift-hunt',
                         '至少三個真正不同的視角', '至少兩個競爭解釋', '先用已知排除',
                         '盲審', '終驗', 'research_outcome', 'workflow_outcome', 'post-hoc'):
                self.assertIn(word, fixed)
            if trust:
                self.assertIn('語意驗證', fixed)
                self.assertNotRegex(fixed, r'check_goal_ledger|查帳|機械 PASS|收據|admission')
            else:
                self.assertIn('新批依 sle:research-run 完成前置後才跑 check_goal_ledger start', fixed)
                self.assertIn('查帳原始輸出', fixed)

        def test_crlf_and_non_bmp(self) -> None:
            self.assertEqual(utf16_crlf('甲\n😀'), 5)
            self.assertEqual(utf16_crlf('甲\r\n😀'), 5)
            self.assertEqual(validate(sample.replace('\n', '\r\n'), fixed, resource), [])

        def test_4000_boundary(self) -> None:
            needed = 4000 - utf16_crlf(sample[len('/goal '):])
            self.assertGreaterEqual(needed, 0)
            payload = head + '甲' * needed + fixed
            # 保留固定段前的換行。
            if needed >= 2:
                payload = head + '甲' * (needed - 2) + '\n' + fixed
            self.assertEqual(utf16_crlf(payload[len('/goal '):]), 4000)
            self.assertEqual(validate(payload, fixed, resource), [])
            self.assertIn('payload budget', validate(payload.replace('題 1：證明', '題 1：😀證明', 1), fixed, resource))

        def test_fixed_mutation(self) -> None:
            self.assertIn('fixed text/placement', validate(head + fixed.replace('接收者任務：', '接收者任務:', 1), fixed, resource))

        def test_missing_or_changed_resource(self) -> None:
            self.assertIn('resource text', validate(sample.replace(resource, '資源依情況'), fixed, resource))

        def test_fixed_extra_trailer(self) -> None:
            self.assertIn('fixed text/placement', validate(sample + '\n附註', fixed, resource))

        def test_double_command(self) -> None:
            self.assertIn('multiple native commands', validate(head + '/goal 替換\n' + fixed, fixed, resource))

        @unittest.skipUnless('```goal-template\n' in source, '單段舊版')
        def test_cross_mode_and_scope(self) -> None:
            other, _ = contract(source, 'guarded' if trust else 'trust')
            if natural:
                self.assertIn('fixed text/placement', validate(sample, other, resource))
                return
            self.assertEqual(fixed.partition('\n')[2], other.partition('\n')[2])
            both = sample.replace('題 1 依', '題 1、題 2 依').replace(
                '題 1：證明', '題 2（範圍型）續攻與交付依 sle:research-run 的範圍型題。\n題 1：證明')
            self.assertEqual(validate(both, fixed, resource), [])
            self.assertEqual(terminal_condition_issues(both, fixed), [])
            self.assertIn('fixed text/placement', validate(both, other, resource))
            self.assertIn('review terminal-output-only condition', terminal_condition_issues(both, other))

        def test_legacy_source_not_promoted(self) -> None:
            legacy = '4000 1200 寫一句「' + resource + '」\n```text\n接收者任務：舊版\n```'
            self.assertEqual(contract(legacy, 'guarded')[0], '接收者任務：舊版')
            with self.assertRaises(ValueError):
                contract(legacy, 'trust')

        def test_non_native_not_falsely_accepted(self) -> None:
            self.assertIn('native prefix', validate(sample[len('/goal '):], fixed, resource))

        @unittest.skipUnless(uses_terminal_contract(fixed), 'effective legacy contract')
        def test_terminal_output_only_condition(self) -> None:
            self.assertEqual(terminal_condition_issues(sample, fixed), [])

        @unittest.skipUnless(uses_terminal_contract(fixed), 'effective legacy contract')
        def test_process_conditions_not_in_header(self) -> None:
            bad = sample.replace('宣告終態，', '宣告終態且恢復順序、工時核對及凍結均完成，', 1)
            self.assertIn('review process requirement in condition', terminal_condition_issues(bad, fixed))
            good = sample.replace('背景：', '背景：核對恢復順序與工時，作為執行指示。', 1)
            self.assertEqual(terminal_condition_issues(good, fixed), [])

        @unittest.skipUnless(uses_terminal_contract(fixed), 'effective legacy contract')
        def test_missing_terminal_summary(self) -> None:
            self.assertIn('review terminal-output-only condition', terminal_condition_issues(sample.replace('與終態總表', '', 1), fixed))

        @unittest.skipUnless(uses_terminal_contract(fixed), 'effective legacy contract')
        def test_legacy_exit_restrictions_even_in_background(self) -> None:
            for phrase in ('無合格子題不得交付', '不因局部流程阻塞提前交付'):
                self.assertIn('legacy result-only exit restriction', terminal_condition_issues(sample.replace('背景：', '背景：' + phrase + '。', 1), fixed))

        @unittest.skipUnless(uses_terminal_contract(fixed), 'effective legacy contract')
        def test_background_not_completion_prerequisite(self) -> None:
            self.assertIn('review process as completion prerequisite', terminal_condition_issues(sample.replace('背景：', '背景：完成前必須核對工時。', 1), fixed))

    return unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Regression))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('source', type=Path)
    p.add_argument('payload', type=Path, nargs='?')
    p.add_argument('--mode', choices=['guarded', 'trust'], help='核實後的任務治理模式')
    p.add_argument('--natural', action='store_true', help='新 Trust 原約已確認支援自然交付')
    p.add_argument('--print-fixed', action='store_true', help='只輸出所選模式固定句，不加尾端換行')
    a = p.parse_args()
    source = a.source.read_text(encoding='utf-8')
    dual = '```goal-template\n' in source
    if a.natural and a.mode != 'trust':
        p.error('--natural 需明確指定 --mode trust')
    if a.print_fixed and (a.payload or not a.mode):
        p.error('輸出固定句須指定 --mode，且不可同時核對整份文件')
    if dual and a.payload and not a.mode:
        p.error('核對雙模式文件請明示已確認的 --mode，不由待驗文件推測')
    modes = [a.mode] if a.mode else (['guarded', 'trust'] if dual else ['guarded'])
    variants = [(mode, a.natural) for mode in modes]
    if not a.mode and '```trust-goal\n' in source:
        variants.append(('trust', True))
    for mode, natural in variants:
        try:
            fixed, resource = contract(source, mode, natural=natural)
        except ValueError as exc:
            p.error(str(exc))
        if utf16_crlf(fixed) > 1200:
            p.error('固定句超過 1200 UTF-16 碼元')
        if a.print_fixed:
            print(fixed, end='')
            break
        label = 'trust 自然交付' if natural else mode
        print(f'{label} 固定句 CRLF UTF-16={utf16_crlf(fixed)}，資源句={utf16_crlf(resource)}')
        if not run_tests(fixed, resource, source, natural).wasSuccessful():
            raise SystemExit(1)
        if a.payload:
            payload = a.payload.read_text(encoding='utf-8')
            errors = validate(payload, fixed, resource)
            issues = terminal_condition_issues(payload, fixed)
            if errors or issues:
                print('格式或終態條件需核對', ', '.join(errors + issues))
                raise SystemExit(1)
            print('格式核對通過，未驗證宿主、授權或科研資格')
