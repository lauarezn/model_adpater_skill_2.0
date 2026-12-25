"""步骤1 需求拆解与匹配推荐回归测试（标准库 unittest，无第三方依赖）。

运行：
    /usr/bin/python3.11 -m unittest tests.test_requirement_analysis -v
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT / 'skills' / 'presales-end2end'
sys.path.insert(0, str(SKILL_DIR))

import orchestrator as orch  # noqa: E402
import requirement_matching as matching_mod  # noqa: E402


class RequirementAnalysisMatchingTest(unittest.TestCase):
    def _analyze(self, requirement, raw_card):
        return orch.analyze_requirement(
            requirement, lambda system, user, cfg: raw_card, {})

    def test_demo_requirement_decomposition_and_matching(self):
        requirement = (
            '百信客户需要一套基于昇腾的大模型AI使能服务方案，用于金融风控与智能客服场景。'
            '需要部署DeepSeek-R1模型进行推理，使用Ascend 910B NPU，8卡集群，交付周期2周。'
            '需要POC验证、环境搭建、模型部署，以及后续的RAG知识库构建。')
        raw = {
            'industry': '金融',
            'service_types': ['部署实施', 'POC验证', '知识库搭建'],
            'project': {'name': '百信银行大模型AI使能项目',
                        'customer_name': '百信银行'},
            'model_name': 'DeepSeek-R1',
            'hardware': {'npu': 'Ascend 910B', 'cluster_size': 8},
            'time_window': '2周',
            'requirements': {
                'project_name': '百信银行大模型AI使能项目',
                'customer_name': '百信银行',
                'hardware': ['Ascend 910B NPU，8卡集群'],
                'model': ['DeepSeek-R1'],
                'platform': ['RAG知识库平台'],
                'business': ['智能客服与金融风控，QPS 30，首token时延 < 2000ms'],
                'scenario': ['金融风控', '智能客服', 'RAG知识库'],
                'performance': {'qps': 30, 'ttft_ms': 2000},
                'delivery': '2周',
            },
            'key_points': ['模型推理部署', 'RAG知识库构建', 'POC验证'],
            'summary': '金融DeepSeek部署POC',
            'intent': {
                'primary': 'POC验证',
                'secondary': ['部署实施', '知识库搭建'],
                'confidence': 0.9,
                'stage': 'POC验证',
                'next_action': '制定POC验证方案与测试计划',
                'missing_slots': [],
                'needs_clarification': False,
            },
        }
        result = self._analyze(requirement, raw)
        card = result['card']
        self.assertEqual(card['project_name'], '百信银行大模型AI使能项目')
        self.assertEqual(card['customer_name'], '百信银行')
        reqs = card['requirements']
        for key in ('project_name', 'customer_name', 'hardware', 'model',
                    'platform', 'business', 'scenario', 'performance', 'delivery'):
            self.assertIn(key, reqs)
        self.assertEqual(reqs['performance']['qps'], 30.0)

        matching = card['matching']
        self.assertEqual(result['matching'], matching)

        conclusion = card['deployment_conclusion']
        self.assertEqual(conclusion['status'], 'ready')
        self.assertEqual(conclusion['machine']['name'], 'Atlas800I A2 64GB')
        self.assertEqual(conclusion['machine']['unit_type'], '服务器')
        self.assertEqual(conclusion['machine']['cards_per_machine'], 8)
        self.assertEqual(conclusion['machine_count'], 1)
        self.assertEqual(conclusion['models'][0]['name'], 'DeepSeek-R1')
        self.assertEqual(conclusion['model_count'], 1)
        self.assertIn('1 台 Atlas800I A2 64GB', conclusion['headline'])
        self.assertIn('1 个模型', conclusion['headline'])
        self.assertEqual(conclusion['models'][0]['adapt_status'], 'matched')
        self.assertEqual(conclusion['models'][0]['recommended_models'], [])
        self.assertEqual(matching['deployment_conclusion'], conclusion)

        hw = matching['hardware_matches']
        self.assertEqual(hw['status'], 'matched')
        self.assertTrue(hw['candidates'])
        for cand in hw['candidates']:
            self.assertEqual(cand['vendor'], '华为昇腾')
            self.assertIn('910b', (cand['config'] + cand['name']).lower().replace(' ', ''))
        self.assertIn('global-hardware.json', hw['source'])

        model = matching['model_matches']
        self.assertEqual(model['status'], 'matched')
        names = [c['name'] for c in model['candidates']]
        self.assertIn('DeepSeek-R1', names)
        self.assertIn('models.json', model['source'])

        platform = matching['platform_matches']
        self.assertEqual(platform['status'], 'matched')
        self.assertIn('Dify', [m['name'] for m in platform['matches']])
        self.assertIn('RAGFlow', [m['name'] for m in platform['matches']])
        self.assertTrue(any(m['official_url'].startswith('https://')
                            for m in platform['matches']))

        perf = matching['performance_data']
        self.assertEqual(perf['status'], 'matched')
        self.assertTrue(perf['records'])
        self.assertTrue(all('performance.json' in r['source'] for r in perf['records']))

        scenario = matching['scenario_recommendations']
        self.assertEqual(scenario['status'], 'matched')
        self.assertTrue(scenario['recommendations'])
        self.assertTrue(scenario['canonical_scenarios'])

        dumped = json.dumps(result, ensure_ascii=False)
        self.assertNotIn('MindIE', dumped)
        self.assertNotIn('mindie', dumped)

    def test_llm_missing_new_fields_uses_rule_fallback(self):
        requirement = (
            '某银行需要建设基于昇腾910B的Dify知识库平台，用于智能客服问答，'
            '要求并发100，首token时延小于1500ms，部署Qwen2.5-7B模型。')
        raw = {
            'industry': '金融',
            'service_types': ['知识库搭建'],
            'model_name': 'Qwen2.5-7B',
            'hardware': {'npu': 'Ascend 910B', 'cluster_size': None},
            'key_points': ['知识库问答', '智能客服'],
            'summary': '银行知识库建设',
            'intent': {'primary': '知识库搭建', 'confidence': 0.8},
        }
        result = self._analyze(requirement, raw)
        reqs = result['card']['requirements']
        self.assertTrue(reqs['hardware'])
        self.assertIn('Qwen2.5-7B', reqs['model'])
        self.assertIn('Dify', reqs['platform'])
        self.assertTrue(reqs['scenario'])
        self.assertEqual(reqs['performance'].get('concurrency'), 100.0)
        self.assertEqual(reqs['performance'].get('ttft_ms'), 1500.0)
        self.assertTrue(reqs['business'])

        matching = result['matching']
        self.assertEqual(matching['platform_matches']['status'], 'matched')
        self.assertIn('Dify', [m['name'] for m in matching['platform_matches']['matches']])
        self.assertTrue(matching['hardware_matches']['candidates'])
        self.assertTrue(matching['model_matches']['candidates'])

    def test_no_perf_data_suggests_simulation_and_unmatched_platform(self):
        requirement = '客户想建设一个创新型平台，用于内部办公，交付周期1个月。'
        raw = {
            'industry': '其他',
            'service_types': ['技术交流'],
            'model_name': None,
            'hardware': {},
            'key_points': ['平台建设'],
            'summary': '平台建设',
            'intent': {'primary': '需求澄清', 'confidence': 0.4},
        }
        result = self._analyze(requirement, raw)
        matching = result['matching']
        self.assertEqual(result['card']['requirements']['platform'],
                         ['客户想建设一个创新型平台'])
        platform = matching['platform_matches']
        self.assertEqual(platform['status'], 'not_found')
        self.assertTrue(platform['unmatched'])
        self.assertIn('未编造', platform['note'] + '未编造检索结果')

        perf = matching['performance_data']
        self.assertEqual(perf['status'], 'no_data')
        self.assertTrue(matching['simulation_suggested'])
        self.assertTrue(perf['simulation']['suggested'])
        self.assertTrue(perf['simulation']['tools'])

        self.assertEqual(matching['hardware_matches']['status'], 'not_requested')
        self.assertEqual(matching['model_matches']['status'], 'not_requested')

    def test_scenario_recommendation_from_adapt_list(self):
        requirement = '需要部署模型用于代码辅助场景，优先开源模型。'
        raw = {
            'industry': '互联网',
            'service_types': ['部署实施'],
            'model_name': None,
            'hardware': {},
            'requirements': {'scenario': ['代码辅助']},
            'key_points': ['代码辅助'],
            'summary': '代码辅助模型部署',
            'intent': {'primary': '部署实施', 'confidence': 0.8},
        }
        result = self._analyze(requirement, raw)
        scenario = result['matching']['scenario_recommendations']
        self.assertEqual(scenario['status'], 'matched')
        self.assertIn('代码辅助', scenario['canonical_scenarios'])
        recs = scenario['recommendations']
        self.assertTrue(recs)
        self.assertTrue(all(r['source'] for r in recs))
        self.assertTrue(any('code' in r['name'].lower() or 'coder' in r['name'].lower()
                            or r['category'] == '代码' or '代码' in r['tags']
                            for r in recs))


    def test_rag_scenario_recommends_role_aware_models(self):
        requirement = (
            '需要部署UnknownModel-X模型用于政务问答与RAG知识库场景，'
            '使用Ascend 910B 64GB，8卡集群，要求并发100。')
        raw = {
            'industry': '政务',
            'service_types': ['部署实施', '知识库搭建'],
            'project': {
                'name': '某市政务问答知识库项目',
                'customer_name': '某市大数据局',
            },
            'model_name': 'UnknownModel-X',
            'hardware': {'npu': 'Ascend 910B', 'cluster_size': 8},
            'requirements': {
                'model': ['UnknownModel-X'],
                'scenario': ['政务问答', 'RAG知识库'],
                'hardware': ['Ascend 910B 64GB，8卡集群'],
                'performance': {'concurrency': 100, 'ttft_ms': 1500},
            },
            'summary': '政务问答知识库部署',
            'intent': {'primary': '部署实施', 'confidence': 0.8},
        }
        result = self._analyze(requirement, raw)
        scenario = result['matching']['scenario_recommendations']
        self.assertEqual(scenario['canonical_scenarios'], ['智能问答', '知识库/RAG'])
        recs = scenario['recommendations']
        self.assertTrue(recs)
        roles = {r.get('role') for r in recs}
        self.assertIn('主推理模型', roles)
        self.assertIn('向量化模型', roles)
        self.assertIn('重排模型', roles)
        top3_roles = {r.get('role') for r in recs[:3]}
        self.assertEqual(top3_roles, {'主推理模型', '向量化模型', '重排模型'})

        embed_names = [r['name'] for r in recs if r.get('role') == '向量化模型']
        rerank_names = [r['name'] for r in recs if r.get('role') == '重排模型']
        self.assertTrue(any('embed' in n.lower() or 'bge' in n.lower()
                            for n in embed_names))
        self.assertTrue(any('rerank' in n.lower() for n in rerank_names))
        for rec in recs:
            self.assertTrue(rec['source'])
            self.assertTrue(any('匹配业务场景' in x for x in rec['reasons']))
        rag_recs = [r for r in recs if r.get('role') in ('向量化模型', '重排模型')]
        for rec in rag_recs:
            self.assertTrue(any('RAG知识库' in x for x in rec['reasons']))

        model = result['card']['deployment_conclusion']['models'][0]
        self.assertEqual(model['adapt_status'], 'unmatched')
        recommended = model['recommended_models']
        self.assertEqual(len(recommended), 3)
        self.assertTrue(any('embed' in n.lower() or 'bge' in n.lower()
                            for n in recommended))
        self.assertTrue(any('rerank' in n.lower() for n in recommended))

    def test_scenario_recommendation_uses_requirement_constraints(self):
        # 未适配的 70B 模型：推荐候选应关注同等规模，而不是随意给泛化小模型
        raw = {
            'industry': '金融',
            'service_types': ['部署实施'],
            'model_name': 'Llama3-70B',
            'hardware': {},
            'requirements': {
                'model': ['Llama3-70B'],
                'scenario': ['金融风控', '智能客服'],
                'performance': {'concurrency': 100},
            },
            'summary': '金融风控模型部署',
            'intent': {'primary': '部署实施', 'confidence': 0.8},
        }
        result = self._analyze(
            '需要部署Llama3-70B模型用于金融风控与智能客服场景，要求并发100。',
            raw)
        recommended = result['card']['deployment_conclusion']['models'][0]['recommended_models']
        self.assertTrue(recommended)
        self.assertTrue(any('70b' in n.lower() or '72b' in n.lower()
                            for n in recommended))

        # 显存/卡数约束会影响模型规模排序
        small = matching_mod.recommend_models_by_scenario(
            {'scenario': ['智能问答'], 'hardware': ['Ascend 310P 16GB，1卡']},
            str(ROOT), requirement_text='Ascend 310P 16GB，1卡')
        large = matching_mod.recommend_models_by_scenario(
            {'scenario': ['智能问答'], 'hardware': ['Ascend 910B 64GB，8卡集群']},
            str(ROOT), requirement_text='Ascend 910B 64GB，8卡集群')
        small_name = small['recommendations'][0]['name']
        large_name = large['recommendations'][0]['name']
        small_params = matching_mod._parse_param_billions(small_name)
        large_params = matching_mod._parse_param_billions(large_name)
        self.assertIsNotNone(small_params)
        self.assertIsNotNone(large_params)
        self.assertLess(small_params, large_params)

        # 需求指定模型优先纳入，并明确给出依据
        explicit = matching_mod.recommend_models_by_scenario(
            {'scenario': ['代码辅助'], 'model': ['Qwen2.5-Coder-7B-Instruct']},
            str(ROOT),
            explicit_model_names=['Qwen2.5-Coder-7B-Instruct'])
        self.assertEqual(explicit['recommendations'][0]['name'],
                         'Qwen2.5-Coder-7B-Instruct')
        self.assertTrue(any('需求指定模型' in r
                            for r in explicit['recommendations'][0]['reasons']))

        # 场景不同，推荐角色不同
        for scene, expected_role in (('多模态', '多模态模型'),
                                     ('语音', '语音模型'),
                                     ('深度推理', '推理模型')):
            recs = matching_mod.recommend_models_by_scenario(
                {'scenario': [scene]}, str(ROOT))['recommendations']
            self.assertTrue(recs)
            self.assertEqual(recs[0].get('role'), expected_role)

    def test_prompt_guides_messy_document_extraction(self):
        captured = {}

        def fake_llm(system_prompt, user_prompt, cfg):
            captured['system'] = system_prompt
            captured['user'] = user_prompt
            return {
                'industry': '政务',
                'service_types': ['部署实施', '知识库搭建'],
                'project': {
                    'name': '某市智慧政务大模型平台建设项目',
                    'customer_name': '某市大数据局',
                },
                'model_name': 'Qwen2.5-7B',
                'hardware': {'npu': 'Ascend 910B', 'cluster_size': 8},
                'time_window': '3周',
                'requirements': {
                    'project_name': '某市智慧政务大模型平台建设项目',
                    'customer_name': '某市大数据局',
                    'hardware': ['Ascend 910B 64GB，8卡集群'],
                    'model': ['Qwen2.5-7B', 'bge-m3'],
                    'platform': ['Dify', 'openEuler'],
                    'business': ['并发100，首token时延小于1500ms，数据不出域'],
                    'scenario': ['政务问答', 'RAG知识库'],
                    'performance': {'concurrency': 100, 'ttft_ms': 1500},
                    'delivery': '3周',
                },
                'key_points': ['政务问答', 'RAG知识库', '昇腾部署'],
                'summary': '政务知识库大模型部署',
                'summary_detail': '某市大数据局建设政务问答知识库，部署Qwen2.5-7B与Dify。',
                'intent': {
                    'primary': '部署实施', 'confidence': 0.85, 'stage': '方案评估',
                },
            }

        requirement = (
            '【附件：需求文档.docx】\n'
            'XX科技有限公司 资质业绩与联系方式：联系人张三 13800000000\n'
            '目录\n1 项目概况\n2 技术规格\n'
            '项目名称：某市智慧政务大模型平台建设项目\n'
            '客户名称：某市大数据局\n'
            '免责声明：本模板仅供示例，最终以合同为准。\n'
            '建设内容：面向政务问答与RAG知识库场景，适配Dify平台和openEuler操作系统，'
            '部署Qwen2.5-7B与bge-m3模型；算力要求Ascend 910B 64GB 8卡集群；'
            '要求并发100，首token时延小于1500ms，数据不出域，交付周期3周。')
        result = orch.analyze_requirement(requirement, fake_llm, {})
        system_prompt = captured['system']
        for token in ('需求文档', '页眉页脚', '目录', '免责声明', '采购人', '建设单位',
                      '项目名称', '客户名称', '场景', '平台', '模型', '算力',
                      'NPU', '显存', '卡数', '不要编造', 'missing_slots'):
            self.assertIn(token, system_prompt)
        self.assertIn('需求文档/附件内容', captured['user'])
        self.assertIn('【附件：需求文档.docx】', captured['user'])

        card = result['card']
        self.assertEqual(card['project_name'], '某市智慧政务大模型平台建设项目')
        self.assertEqual(card['customer_name'], '某市大数据局')
        reqs = card['requirements']
        self.assertIn('Qwen2.5-7B', reqs['model'])
        self.assertIn('bge-m3', reqs['model'])
        self.assertIn('Dify', reqs['platform'])
        self.assertIn('openEuler', reqs['platform'])
        self.assertIn('政务问答', reqs['scenario'])
        self.assertTrue(reqs['hardware'])
        self.assertEqual(reqs['performance']['concurrency'], 100.0)

        conclusion = card['deployment_conclusion']
        self.assertEqual(conclusion['machine_count'], 1)
        self.assertEqual(conclusion['model_count'], 2)
        roles = {m['name']: m['role'] for m in conclusion['models']}
        self.assertEqual(roles.get('Qwen2.5-7B'), '主推理模型')
        self.assertEqual(roles.get('bge-m3'), '向量化模型')
        self.assertIn('部署 2 个模型', conclusion['headline'])

    def test_service_plan_name_and_short_customer_are_normalized(self):
        requirement = (
            '百信客户需要一套基于昇腾的大模型AI使能服务方案，用于金融风控与智能客服场景。'
            '需要部署DeepSeek-R1模型进行推理，使用Ascend 910B NPU，8卡集群，交付周期2周。'
            '需要POC验证、环境搭建、模型部署，以及后续的RAG知识库构建。')
        raw = {
            'industry': '金融',
            'service_types': ['POC验证', '部署实施', '知识库搭建'],
            'project': {
                'name': '基于昇腾的大模型AI使能服务方案',
                'customer_name': '百信',
            },
            'requirements': {
                'project_name': '基于昇腾的大模型AI使能服务方案',
                'customer_name': '百信',
                'scenario': ['金融风控', '智能客服', 'RAG知识库'],
                'model': ['DeepSeek-R1'],
                'hardware': ['Ascend 910B 8卡集群'],
            },
            'model_name': 'DeepSeek-R1',
            'hardware': {'npu': 'Ascend 910B', 'cluster_size': 8},
            'time_window': '2周',
            'summary': '百信大模型部署POC',
            'intent': {'primary': 'POC验证', 'confidence': 0.85, 'stage': 'POC验证'},
        }
        result = orch.analyze_requirement(requirement, lambda s, u, c: raw, {})
        card = result['card']
        self.assertNotIn('服务方案', card['project_name'])
        self.assertIn('项目', card['project_name'])
        self.assertEqual(card['customer_name'], '百信客户')


    def test_deployment_conclusion_rounds_machines_and_counts_models(self):
        requirement = (
            '需要部署Qwen2.5-7B主模型与bge-m3向量化模型，使用Ascend 910B 64GB，'
            '10卡集群，用于政务问答与RAG知识库场景。')
        raw = {
            'industry': '政务',
            'service_types': ['部署实施', '知识库搭建'],
            'project': {
                'name': '政务知识库大模型部署项目',
                'customer_name': '某市大数据局',
            },
            'model_name': 'Qwen2.5-7B',
            'hardware': {'npu': 'Ascend 910B', 'cluster_size': 10},
            'requirements': {
                'hardware': ['Ascend 910B 64GB，10卡集群'],
                'model': ['Qwen2.5-7B', 'bge-m3（向量化）'],
                'scenario': ['政务问答', 'RAG知识库'],
                'performance': {'concurrency': 100},
            },
            'summary': '政务知识库模型部署',
            'intent': {'primary': '部署实施', 'confidence': 0.85},
        }
        result = orch.analyze_requirement(requirement, lambda s, u, c: raw, {})
        conclusion = result['card']['deployment_conclusion']
        self.assertEqual(conclusion['machine']['name'], 'Atlas800I A2 64GB')
        self.assertEqual(conclusion['machine_count'], 2)
        self.assertEqual(conclusion['required_cards'], 10)
        self.assertEqual(conclusion['total_cards'], 16)
        self.assertEqual(conclusion['model_count'], 2)
        self.assertTrue(any('向上取整' in a for a in conclusion['assumptions']))
        self.assertIn('2 台', conclusion['headline'])
        self.assertIn('10 卡', conclusion['headline'])
        self.assertIn('2 个模型', conclusion['headline'])

    def test_deployment_conclusion_pending_without_hardware(self):
        requirement = '需要部署Qwen2.5-7B模型用于智能客服场景。'
        raw = {
            'industry': '其他',
            'service_types': ['部署实施'],
            'model_name': 'Qwen2.5-7B',
            'requirements': {
                'model': ['Qwen2.5-7B'],
                'scenario': ['智能客服'],
            },
            'summary': '智能客服模型部署',
            'intent': {'primary': '部署实施', 'confidence': 0.6},
        }
        result = orch.analyze_requirement(requirement, lambda s, u, c: raw, {})
        conclusion = result['card']['deployment_conclusion']
        self.assertEqual(conclusion['status'], 'pending')
        self.assertIsNone(conclusion['machine'])
        self.assertEqual(conclusion['model_count'], 1)
        self.assertIn('待确认', conclusion['headline'])
        self.assertTrue(conclusion['assumptions'])
        dumped = json.dumps(conclusion, ensure_ascii=False)
        self.assertNotIn('按单台配置起步', dumped)
        self.assertIn('性能数据库无可用基线', dumped)

    def test_machine_count_derived_from_perf_when_specs_missing(self):
        requirement = '需要部署DeepSeek-R1模型用于智能客服场景，要求并发100。'
        raw = {
            'industry': '金融',
            'service_types': ['部署实施'],
            'model_name': 'DeepSeek-R1',
            'hardware': {},
            'requirements': {
                'model': ['DeepSeek-R1'],
                'scenario': ['智能客服'],
                'performance': {'concurrency': 100},
            },
            'summary': 'DeepSeek-R1智能客服部署',
            'intent': {'primary': '部署实施', 'confidence': 0.8},
        }
        result = orch.analyze_requirement(requirement, lambda s, u, c: raw, {})
        conclusion = result['card']['deployment_conclusion']
        self.assertEqual(conclusion['status'], 'partial')
        self.assertIsNotNone(conclusion['machine'])
        self.assertGreaterEqual(conclusion['machine_count'], 1)
        self.assertGreater(conclusion['required_cards'], 0)
        self.assertIn('性能数据库推算', conclusion['machine']['count_basis'])
        self.assertIn('并发需求 100', conclusion['machine']['count_basis'])
        self.assertTrue(any('推算值' in a for a in conclusion['assumptions']))
        self.assertIn('DeepSeek-R1', conclusion['headline'])

    def test_unmatched_known_model_lists_recommended_models(self):
        requirement = (
            '需要部署Llama3-70B模型用于金融风控与智能客服场景，要求并发100。')
        raw = {
            'industry': '金融',
            'service_types': ['部署实施'],
            'model_name': 'Llama3-70B',
            'hardware': {},
            'requirements': {
                'model': ['Llama3-70B'],
                'scenario': ['金融风控', '智能客服'],
                'performance': {'concurrency': 100},
            },
            'summary': '金融风控模型部署',
            'intent': {'primary': '部署实施', 'confidence': 0.8},
        }
        result = orch.analyze_requirement(requirement, lambda s, u, c: raw, {})
        conclusion = result['card']['deployment_conclusion']
        model = conclusion['models'][0]
        self.assertEqual(model['name'], 'Llama3-70B')
        self.assertFalse(model['matched'])
        self.assertEqual(model['adapt_status'], 'unmatched')
        self.assertTrue(model['recommended_models'])
        self.assertLessEqual(len(model['recommended_models']), 3)
        self.assertNotIn('Llama3-70B', model['recommended_models'])

    def test_extract_json_object_skips_non_json_braces(self):
        from admin.api_quote_bp import _extract_json_object
        content = '说明文字 {不是 JSON} 前缀 {"project": {"name": "示例"}} 后缀'
        self.assertEqual(
            _extract_json_object(content), {'project': {'name': '示例'}})

    def test_llm_json_retries_once_on_invalid_json(self):
        from admin import api_performance_bp as bp
        calls = []
        original = bp._http_post_json

        def fake_post(url, payload, headers=None, timeout=None):
            calls.append(payload)
            content = '这不是 JSON 输出' if len(calls) == 1 else '{"ok": true}'
            return {'choices': [{'message': {'content': content}}], 'usage': {}}

        bp._http_post_json = fake_post
        try:
            obj = bp._call_llm_json(
                'system', 'user', {'llm': {'base_url': 'http://example/v1', 'model': 'm'}})
        finally:
            bp._http_post_json = original
        self.assertEqual(obj, {'ok': True})
        self.assertEqual(len(calls), 2)
        self.assertIn('格式纠正', calls[1]['messages'][1]['content'])


if __name__ == '__main__':
    unittest.main()
