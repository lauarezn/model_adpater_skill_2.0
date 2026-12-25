"""售前流水线核心逻辑的回归测试（标准库 unittest，无第三方依赖）。

运行：
    /usr/bin/python3.11 -m unittest discover -s tests -v
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT / 'skills' / 'presales-end2end'
sys.path.insert(0, str(SKILL_DIR))

import orchestrator as orch          # noqa: E402
import doc_generator as docgen       # noqa: E402
import presales_cache as cache       # noqa: E402


class SectionParsingTest(unittest.TestCase):
    def test_norm_title_strips_numbering(self):
        self.assertEqual(orch._norm_title('1. 项目背景与需求分析'), '项目背景与需求分析')
        self.assertEqual(orch._norm_title('三、模型选型与适配说明'), '模型选型与适配说明')

    def test_split_sections_keeps_order(self):
        md = '前言\n## 1. 背景\na\n## 2. 架构\nb'
        pre, secs = orch._split_md_sections(md)
        self.assertEqual(pre, '前言')
        self.assertEqual([t for t, _ in secs], ['1. 背景', '2. 架构'])

    def test_strip_truncated_table(self):
        complete = '正文\n| A | B |\n|---|---|\n| 1 | 2 |'
        self.assertEqual(orch._strip_truncated_table(complete), complete)
        truncated = '正文\n| A | B |\n| 1 | 2 |'
        self.assertEqual(orch._strip_truncated_table(truncated), '正文')


class SectionRepairTest(unittest.TestCase):
    def setUp(self):
        self.tpl = orch.parse_proposal_template('technical_proposal.md', str(ROOT))
        self.card = {
            'industry': '金融', 'model_name': 'DeepSeek-R1',
            'hardware': {'npu': 'Ascend 910B', 'cluster_size': 8},
            'service_types': ['部署实施'], 'time_window': '2周',
        }

    def test_missing_sections_are_filled(self):
        md = '## 1. 项目背景与需求分析\n' + ('背景内容。' * 30)
        fixed = orch._repair_sections(md, self.tpl, self.card, '需求', None, str(ROOT))
        _, secs = orch._split_md_sections(fixed)
        titles = [orch._norm_title(t) for t, _ in secs]
        for expect in ('项目背景与需求分析', '总体技术架构', '模型选型与适配说明',
                       '部署实施方案', '服务项与工作量', '交付计划与里程碑'):
            self.assertIn(expect, titles)

    def test_model_section_uses_real_catalog_data(self):
        fixed = orch._repair_sections('## 1. 背景\n短', self.tpl, self.card,
                                       '需求', None, str(ROOT))
        _, secs = orch._split_md_sections(fixed)
        model_sec = next(txt for t, txt in secs
                         if '选型' in orch._norm_title(t))
        self.assertTrue(orch._has_complete_table(model_sec))
        self.assertIn('适配清单登记型号', model_sec)
        self.assertNotIn('未在适配清单检索到同名型号', model_sec)


class CodeSanitizeTest(unittest.TestCase):
    def test_fake_codes_removed_real_kept(self):
        md = ('| 服务编码 | 名称 |\n|---|---|\n'
              '| ASC-FIN-POC-01 | POC |\n| 45SC0112 | 环境部署 |\n'
              '正文提到 ASC-FIN-ENV-02 与真实 45SC0113。')
        out = orch._sanitize_proposal_codes(md, str(ROOT))
        self.assertNotIn('ASC-FIN-POC-01', out)
        self.assertNotIn('ASC-FIN-ENV-02', out)
        self.assertIn('45SC0112', out)
        self.assertIn('45SC0113', out)

    def test_product_names_untouched(self):
        md = '采用 DeepSeek-R1 与 Atlas-800I-A2 部署。'
        self.assertEqual(orch._sanitize_proposal_codes(md, str(ROOT)), md)


class QuoteSectionTest(unittest.TestCase):
    def test_render_quote_section(self):
        items = [{'code': '45SC0112', 'name': '环境部署', 'days': 2,
                  'price_per_day': 6000, 'amount': 12000}]
        text = orch._render_quote_section(items, 2, 12000, 6000, '壹万贰仟元整')
        self.assertIn('| 45SC0112 | 环境部署 | 2 | 6000 | 12,000 |', text)
        self.assertIn('¥12,000', text)
        self.assertIn('壹万贰仟元整', text)

    def test_apply_quote_section_overrides_llm_numbers(self):
        md = '## 5. 服务项与工作量\n| 服务编码 | 人天 |\n|---|---|\n| BAD | 99 |\n'
        quote = {'items': [{'code': '45SC0112', 'name': '环境部署', 'days': 2,
                            'price_per_day': 6000, 'amount': 12000}],
                 'total_days': 2, 'total_amount': 12000,
                 'price_per_day': 6000, 'total_amount_cn': '壹万贰仟元整'}
        out = orch._apply_quote_section(md, quote)
        self.assertNotIn('BAD', out)
        self.assertIn('45SC0112', out)
        self.assertIn('12,000', out)


class DocTableTest(unittest.TestCase):
    def test_parse_table(self):
        headers, rows = docgen._parse_md_table(['| A | B |', '|---|---|', '| 1 | 2 |'])
        self.assertEqual(headers, ['A', 'B'])
        self.assertEqual(rows, [['1', '2']])

    def test_truncated_table_returns_empty(self):
        headers, rows = docgen._parse_md_table(['| A | B |', '| 1 | 2 |'])
        self.assertEqual((headers, rows), ([], []))

    def test_strip_emphasis(self):
        self.assertEqual(docgen._strip_md_emphasis('**重点**与`代码`'), '重点与代码')


class CacheTest(unittest.TestCase):
    def test_set_get_and_clear(self):
        key = cache.make_key('unit-test', {'x': 1}, str(ROOT))
        cache.set(key, {'v': 42}, str(ROOT))
        self.assertEqual(cache.get(key, str(ROOT)), {'v': 42})
        cache.clear(str(ROOT))
        self.assertIsNone(cache.get(key, str(ROOT)))

    def test_key_changes_with_payload(self):
        a = cache.make_key('proposal', {'r': 'x'}, str(ROOT))
        b = cache.make_key('proposal', {'r': 'y'}, str(ROOT))
        self.assertNotEqual(a, b)


class MCPHandshakeTest(unittest.TestCase):
    def test_battlepack_server_lists_tools(self):
        script = SKILL_DIR / 'mcp_servers' / 'battlepack_server.py'
        msgs = [
            json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                        'params': {'protocolVersion': '2024-11-05'}}),
            json.dumps({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}),
            json.dumps({'jsonrpc': '2.0', 'id': 3, 'method': 'resources/list'}),
        ]
        out = subprocess.run([sys.executable, str(script)],
                             input='\n'.join(msgs) + '\n', capture_output=True,
                             text=True, timeout=60)
        lines = [json.loads(ln) for ln in out.stdout.splitlines() if ln.strip()]
        by_id = {m['id']: m['result'] for m in lines}
        self.assertEqual(by_id[1]['serverInfo']['name'], 'ascend-presales-battlepack')
        self.assertEqual(by_id[1]['protocolVersion'], '2024-11-05')
        self.assertIn('match_battlepack',
                      [t['name'] for t in by_id[2]['tools']])
        self.assertEqual(by_id[3]['resources'], [])


if __name__ == '__main__':
    unittest.main()
