import json
import runpy
import unittest
from pathlib import Path

import yaml


catalogs = runpy.run_path(str(Path(__file__).with_name('check-model-catalogs.py')))


class CatalogTests(unittest.TestCase):
    def test_transitive_fallback_limits_both_clients(self):
        groups = catalogs['catalog']()
        groups['smaller'] = [{'info': {'mode': 'chat', 'maxInputTokens': 64000, 'maxOutputTokens': 8192}}]
        fallbacks = {'implementation-pool': ['qwen4-35b'], 'qwen4-35b': ['smaller']}
        resolved = {name: list(catalogs['routes'](groups, fallbacks, name)) for name in groups}
        files = {path.name: raw for path, raw in catalogs['generated_files'](resolved)}
        secret = next(doc for doc in yaml.safe_load_all(files['externalsecret.yaml'])
                      if doc['metadata']['name'] == 'courier-executor')
        config = json.loads(secret['spec']['target']['template']['data']['OPENCODE_CONFIG_CONTENT'])
        pool = config['provider']['litellm']['models']['implementation-pool']
        self.assertEqual(pool['limit'], {'context': 64000, 'output': 8192})
        self.assertRegex(files['configmap.yaml'], r'id: "implementation-pool".*contextWindow: 64000, maxTokens: 8192')

    def test_separate_input_and_output_constraints(self):
        deployments = [
            {'info': {'maxTokens': 100000, 'maxInputTokens': 80000, 'maxOutputTokens': 20000}},
            {'info': {'maxInputTokens': 100000, 'maxOutputTokens': 4096}},
        ]
        self.assertEqual(catalogs['limits']('test-pool', deployments),
                         {'context': 84096, 'input': 80000, 'output': 4096})

    def test_invalid_routes(self):
        for target in ('missing', 'pool'):
            with self.subTest(target=target), self.assertRaises(ValueError):
                list(catalogs['routes']({'pool': [{}]}, {'pool': [target]}, 'pool'))


if __name__ == '__main__':
    unittest.main()
