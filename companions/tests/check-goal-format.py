"""以有效版本的 research-goal/SKILL.md 核對純文字 Goal，不呼叫宿主或研究服務。

python companions/tests/check-goal-format.py <SKILL.md>
python companions/tests/check-goal-format.py <SKILL.md> --print-fixed
python companions/tests/check-goal-format.py <SKILL.md> <goal.txt>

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


def contract(source: str) -> tuple[str, str]:
    """取唯一的 trust-goal 固定句與資源句。"""
    src = norm(source)
    blocks = re.findall(r'^```trust-goal\n(接收者任務：trust。.*?)\n```$', src, re.M | re.S)
    resources = re.findall(r'寫一句「(本 goal 不授權額外付費；[^」]+)」', src)
    if len(blocks) != 1 or len(resources) != 1 or '4000' not in src or '1200' not in src:
        raise ValueError('無法辨識唯一有效的固定段、長度限制與資源句')
    if blocks[0].count('接收者任務：') != 1:
        raise ValueError('固定段只能有一個接收者任務')
    return blocks[0], resources[0]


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
    if not re.search('收場.*才算完成', body.split('\n', 1)[0]):      # 首行是完成條件，宿主照它判斷做完沒，寫在別處不算
        errs.append('completion without 收場')
    if body.count('接收者任務：') != 1:
        errs.append('multiple recipient instructions')
    if body.count(resource) != 1:
        errs.append('resource text')
    if any(l.startswith('/goal ') for l in body.splitlines()):
        errs.append('multiple native commands')
    return errs


def run_tests(fixed: str, resource: str) -> unittest.TestResult:
    # 只測合成文字，不啟動研究。
    condition = '/goal 題 1 說明終態、依據與限制，做完「收場」才算完成。'
    head = condition + '\n背景：純文字回歸 fixture；不啟動研究。\n' + resource + '\n題 1：證明或給出反例。\n'
    sample = head + fixed

    class Regression(unittest.TestCase):
        def test_exact_current_contract(self) -> None:
            self.assertEqual(validate(sample, fixed, resource), [])

        def test_completion_reaches_wrap_up(self) -> None:
            stop_early = sample.replace('做完「收場」才算完成', '終驗通過即完成', 1)
            for bad in (stop_early, stop_early.replace('背景：', '背景：上一輪做完收場才算完成。', 1)):
                self.assertIn('completion without 收場', validate(bad, fixed, resource))
            no_merge = sample.replace('做完「收場」才算', '做完「收場」裡准許的部分，列出留著什麼和原因，才算', 1)
            self.assertEqual(validate(no_merge, fixed, resource), [])

        def test_exclusive_recipient(self) -> None:
            bad = head + '接收者任務：另一模式\n' + fixed
            self.assertIn('multiple recipient instructions', validate(bad, fixed, resource))

        def test_fixed_content(self) -> None:
            for word in ('sle:rigor', 'sle:research-run', '獨立審查', '漂移', '終驗', '自然交付', '做完收場'):
                self.assertIn(word, fixed)
            self.assertNotRegex(fixed, r'六欄|終態總表|題 N 結果|最後一回合|查帳|帳本|(?i:guard)')

        def test_crlf_and_non_bmp(self) -> None:
            self.assertEqual(utf16_crlf('甲\n😀'), 5)
            self.assertEqual(utf16_crlf('甲\r\n😀'), 5)
            self.assertEqual(validate(sample.replace('\n', '\r\n'), fixed, resource), [])

        def test_4000_boundary(self) -> None:
            needed = 4000 - utf16_crlf(sample[len('/goal '):])
            self.assertGreaterEqual(needed, 2)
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

        def test_non_native_not_falsely_accepted(self) -> None:
            self.assertIn('native prefix', validate(sample[len('/goal '):], fixed, resource))

    return unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Regression))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('source', type=Path)
    p.add_argument('payload', type=Path, nargs='?')
    p.add_argument('--print-fixed', action='store_true', help='只輸出固定句，不加尾端換行')
    a = p.parse_args()
    if a.print_fixed and a.payload:
        p.error('輸出固定句時不可同時核對整份文件')
    try:
        fixed, resource = contract(a.source.read_text(encoding='utf-8'))
    except ValueError as exc:
        p.error(str(exc))
    if utf16_crlf(fixed) > 1200:
        p.error('固定句超過 1200 UTF-16 碼元')
    if a.print_fixed:
        print(fixed, end='')
        raise SystemExit(0)
    print(f'固定句 CRLF UTF-16={utf16_crlf(fixed)}，資源句={utf16_crlf(resource)}')
    if not run_tests(fixed, resource).wasSuccessful():
        raise SystemExit(1)
    if a.payload:
        errors = validate(a.payload.read_text(encoding='utf-8'), fixed, resource)
        if errors:
            print('格式需核對', ', '.join(errors))
            raise SystemExit(1)
        print('格式核對通過，未驗證宿主、授權或科研資格')
