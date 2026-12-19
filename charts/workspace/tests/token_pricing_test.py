"""Tests for workspace-plane model pricing & estimated cost (#573, Phase 2)."""

import json
import os
import sys
import unittest
from decimal import Decimal
from unittest import mock

_WORKSPACE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if _WORKSPACE_DIR not in sys.path:
    sys.path.insert(0, _WORKSPACE_DIR)

import token_pricing as tp
import token_usage as tu


class ResolveModelRatesTest(unittest.TestCase):
    def test_exact_match_and_case_insensitive(self):
        key, rates = tp.resolve_model_rates('Claude-Sonnet-4-6')
        self.assertEqual(key, 'claude-sonnet-4-6')
        self.assertIsNotNone(rates)
        self.assertEqual(rates.input, Decimal('3.00'))
        self.assertEqual(rates.cache_read, Decimal('0.30'))
        self.assertEqual(rates.cache_write, Decimal('3.75'))
        self.assertEqual(rates.output, Decimal('15.00'))

    def test_longest_boundary_prefix_match(self):
        # Dated snapshot must match claude-sonnet-4-5, not claude-sonnet-4.
        key, rates = tp.resolve_model_rates('claude-sonnet-4-5-20250929')
        self.assertEqual(key, 'claude-sonnet-4-5')
        self.assertIsNotNone(rates)

        # Context-window suffix like [1m] uses '[' as a boundary.
        key2, rates2 = tp.resolve_model_rates('claude-opus-4-6[1m]')
        self.assertEqual(key2, 'claude-opus-4-6')
        self.assertEqual(rates2.input, Decimal('5.00'))

        # Opus 4.1 snapshot matches claude-opus-4-1 ($15), not claude-opus-4-6 ($5).
        key3, rates3 = tp.resolve_model_rates('claude-opus-4-1-20250805')
        self.assertEqual(key3, 'claude-opus-4-1')
        self.assertEqual(rates3.input, Decimal('15.00'))

    def test_unknown_and_sentinel_models_return_none(self):
        for bad in ('', '   ', 'unattributed', '<synthetic>', 'unknown-model-9000',
                    'claude-sonnet-40'):  # no boundary after claude-sonnet-4
            key, rates = tp.resolve_model_rates(bad)
            self.assertIsNone(key, f'expected None for {bad!r}')
            self.assertIsNone(rates, f'expected None for {bad!r}')


class PriceUsageBlockTest(unittest.TestCase):
    def test_four_class_cost_math_exact_microdollars(self):
        # 1M fresh ($3.00) + 2M cache_read ($0.60) + 500k cache_write ($1.875)
        # + 100k output ($1.50) = $6.975 = 6,975,000 microdollars.
        block = tu.public_block({
            'input': 1_000_000,
            'cache_read': 2_000_000,
            'cache_write': 500_000,
            'output': 100_000,
            'records': 4,
            'by_model': {
                'claude-sonnet-4-5-20250929': {
                    'input': 1_000_000,
                    'cache_read': 2_000_000,
                    'cache_write': 500_000,
                    'output': 100_000,
                    'records': 4,
                },
            },
        })
        cost = tp.price_usage_block(block)
        self.assertTrue(cost['is_estimate'])
        self.assertEqual(cost['currency'], 'USD')
        self.assertEqual(cost['estimated_microdollars'], 6_975_000)
        self.assertEqual(cost['estimated_usd'], 6.975)
        self.assertEqual(cost['by_class_usd'], {
            'input': 3.0,
            'cache_read': 0.6,
            'cache_write': 1.875,
            'output': 1.5,
        })
        self.assertEqual(cost['priced_tokens'], 3_600_000)
        self.assertEqual(cost['unpriced_tokens'], 0)
        self.assertEqual(cost['legacy_unpriced_tokens'], 0)
        self.assertEqual(cost['unpriced_models'], [])
        self.assertEqual(cost['by_model']['claude-sonnet-4-5-20250929']['matched_rule'],
                         'claude-sonnet-4-5')

    def test_unknown_model_and_legacy_tokens_never_guessed(self):
        block = tu.public_block({
            'input': 1000,
            'cache_read': 0,
            'cache_write': 0,
            'output': 500,
            'legacy_input_combined': 40_000,
            'records': 2,
            'by_model': {
                'claude-haiku-4-5-20251001': {
                    'input': 1000, 'cache_read': 0, 'cache_write': 0, 'output': 0, 'records': 1,
                },
                'mystery-llm-v1': {
                    'input': 0, 'cache_read': 0, 'cache_write': 0, 'output': 500, 'records': 1,
                },
            },
        })
        cost = tp.price_usage_block(block)
        # Only the 1000 haiku input tokens ($1/MTok = 1000 microdollars = $0.001) are priced.
        self.assertEqual(cost['estimated_microdollars'], 1000)
        self.assertEqual(cost['estimated_usd'], 0.001)
        self.assertEqual(cost['priced_tokens'], 1000)
        self.assertEqual(cost['unpriced_tokens'], 500)
        self.assertEqual(cost['legacy_unpriced_tokens'], 40_000)
        self.assertEqual(cost['unpriced_models'], ['mystery-llm-v1'])
        self.assertFalse(cost['by_model']['mystery-llm-v1']['priced'])
        self.assertIsNone(cost['by_model']['mystery-llm-v1']['estimated_usd'])

    def test_gemini_fractional_cache_read_precision(self):
        # gemini-2.5-pro cache_read is $0.3125/MTok; 1,000,000 tokens -> 312,500 microdollars.
        block = tu.public_block({
            'input': 0, 'cache_read': 1_000_000, 'cache_write': 0, 'output': 0,
            'by_model': {
                'gemini-2.5-pro': {
                    'input': 0, 'cache_read': 1_000_000, 'cache_write': 0, 'output': 0, 'records': 1,
                },
            },
        })
        cost = tp.price_usage_block(block)
        self.assertEqual(cost['estimated_microdollars'], 312_500)
        self.assertEqual(cost['estimated_usd'], 0.3125)


class ConfigLoadingTest(unittest.TestCase):
    def test_override_merges_and_adds_custom_model(self):
        cfg = json.dumps({
            'asOf': '2027-01-15',
            'models': {
                'claude-sonnet-4-6': {'input': 2.0, 'cache_read': 0.2, 'cache_write': 2.5, 'output': 10.0},
                'my-custom-model': {'input': 1.0, 'cache_read': 0.1, 'cache_write': 1.25, 'output': 4.0},
                'claude-3-5-haiku': None,  # opt-out built-in
            },
        })
        tbl = tp.load_price_table(cfg)
        self.assertEqual(tbl.source, 'values')
        self.assertEqual(tbl.as_of, '2027-01-15')
        self.assertEqual(tbl.warnings, ())
        self.assertEqual(tp.resolve_model_rates('claude-sonnet-4-6', tbl)[1].input, Decimal('2.0'))
        self.assertEqual(tp.resolve_model_rates('my-custom-model-v2', tbl)[0], 'my-custom-model')
        self.assertIsNone(tp.resolve_model_rates('claude-3-5-haiku', tbl)[1])
        # Unmentioned built-ins are preserved.
        self.assertIsNotNone(tp.resolve_model_rates('claude-opus-4-6', tbl)[1])

    def test_replace_mode_discards_defaults(self):
        tbl = tp.load_price_table({
            'replace': True,
            'asOf': '2027-02-01',
            'models': {'only-model': {'input': 1.0, 'output': 2.0}},
        })
        self.assertIsNone(tp.resolve_model_rates('claude-sonnet-4-6', tbl)[1])
        self.assertEqual(tp.resolve_model_rates('only-model', tbl)[1].output, Decimal('2.0'))

    def test_malformed_json_and_negative_rates_degrade_safely(self):
        bad_json = tp.load_price_table('{not json')
        self.assertEqual(bad_json.source, 'default')
        self.assertIn('pricing_invalid_json', bad_json.warnings)
        self.assertIsNotNone(tp.resolve_model_rates('claude-sonnet-4-6', bad_json)[1])

        bad_rate = tp.load_price_table({
            'models': {
                'bad-model': {'input': -5.0, 'output': 1.0},
                'good-model': {'input': 1.0, 'output': 2.0},
            },
        })
        self.assertIn('pricing_invalid_rates:bad-model', bad_rate.warnings)
        self.assertIsNone(tp.resolve_model_rates('bad-model', bad_rate)[1])
        self.assertIsNotNone(tp.resolve_model_rates('good-model', bad_rate)[1])

    def test_values_yaml_in_sync_with_defaults(self):
        try:
            import yaml
        except ImportError:
            self.skipTest('PyYAML not installed')
        values_path = os.path.join(_WORKSPACE_DIR, 'values.yaml')
        with open(values_path, 'r', encoding='utf-8') as f:
            values = yaml.safe_load(f)
        pricing = values.get('pricing')
        self.assertIsInstance(pricing, dict, 'values.yaml must define pricing:')
        self.assertEqual(pricing.get('asOf'), tp.DEFAULT_PRICING_AS_OF)
        tbl = tp.load_price_table(pricing)
        self.assertEqual(tbl.warnings, ())
        self.assertEqual(set(tbl.models.keys()), set(tp.DEFAULT_MODEL_PRICES.keys()))
        default_tbl = tp.load_price_table('')
        self.assertEqual(tbl.models, default_tbl.models)


class ServerIntegrationTest(unittest.TestCase):
    def test_with_build_tokens_attaches_estimated_cost(self):
        import server
        threads = tu.public_block({
            'input': 100_000, 'cache_read': 0, 'cache_write': 0, 'output': 20_000,
            'records': 1,
            'by_model': {
                'claude-sonnet-4-6': {
                    'input': 100_000, 'cache_read': 0, 'cache_write': 0, 'output': 20_000, 'records': 1,
                },
            },
        }, sessions=1)
        builds = tu.public_block({
            'input': 200_000, 'cache_read': 1_000_000, 'cache_write': 0, 'output': 50_000,
            'records': 2,
            'by_model': {
                'claude-opus-4-6': {
                    'input': 200_000, 'cache_read': 1_000_000, 'cache_write': 0, 'output': 50_000, 'records': 2,
                },
            },
        }, tasks=1)
        with mock.patch.object(
            server.ClaudeTaskManager,
            'build_token_totals',
            return_value=(builds, tu.coverage_summary(measured=1)),
        ):
            out = server.ProductMetricsCollector._with_build_tokens({
                'total': 120_000,
                'input': 100_000,
                'output': 20_000,
                'per_session_avg': 120_000,
                'threads': threads,
                'coverage': tu.coverage_summary(measured=1),
            })
        self.assertIn('cost', out)
        cost = out['cost']
        self.assertTrue(cost['is_estimate'])
        # Threads: 100k*$3/M ($0.30) + 20k*$15/M ($0.30) = $0.60
        self.assertEqual(cost['threads']['estimated_usd'], 0.6)
        # Builds: 200k*$5/M ($1.00) + 1M*$0.50/M ($0.50) + 50k*$25/M ($1.25) = $2.75
        self.assertEqual(cost['builds']['estimated_usd'], 2.75)
        # Combined: $3.35
        self.assertEqual(cost['estimated_usd'], 3.35)
        self.assertEqual(cost['all']['estimated_usd'], 3.35)
        self.assertEqual(out['coverage']['measured_assistants'], ['claude'])
        self.assertIn('antigravity', out['coverage']['thread_measured_assistants'])


if __name__ == '__main__':
    unittest.main()
