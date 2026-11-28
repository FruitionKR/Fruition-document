"""ai_price_drift 파싱·비교 로직 테스트. 실행: python3 -m unittest discover -s scripts -p 'test_*.py'"""
import unittest
from datetime import datetime, timezone

import ai_price_drift as drift

JAVA = '''
    new AiModel("openai", "gpt-6-luna", "GPT-6 Luna"),
    new AiModel("gemini", "gemini-3.8-flash", "Gemini 3.8 Flash"),
    new AiModel("claude", "claude-opus-5-5", "Claude Opus 5.5")
'''
SQL = '''
    ('openai', 'gpt-6-luna',    '2026-01-01T00:00:00Z',  0.10,  0.50, 0.01,  0.125, NULL, NULL),
    ('gemini', 'gemini-3.8-flash', '2026-01-01T00:00:00Z', 0.75,  3.75, 0.075, 0.75, NULL, NULL),
    ('gemini', 'gemini-3.8-flash', '2027-01-01T00:00:00Z', 1.50,  7.50, 0.15,  1.50, NULL, NULL),
'''
NOW = datetime(2026, 10, 10, tzinfo=timezone.utc)


class DriftTest(unittest.TestCase):

    def test_catalog_and_seed_are_parsed(self):
        self.assertEqual(drift.catalog_models(JAVA), [('openai', 'gpt-6-luna'), ('gemini', 'gemini-3.8-flash'),
                                                      ('claude', 'claude-opus-5-5')])
        seeded = drift.seeded_prices(SQL, NOW)
        self.assertEqual(seeded[('openai', 'gpt-6-luna')]['cache_write'], 0.125)
        # 아직 적용 전인 2027 행이 아니라 지금 적용 중인 행을 쓴다.
        self.assertEqual(seeded[('gemini', 'gemini-3.8-flash')]['input'], 0.75)
        self.assertEqual(drift.seeded_prices(SQL, datetime(2027, 2, 1, tzinfo=timezone.utc))
                         [('gemini', 'gemini-3.8-flash')]['input'], 1.5)

    def test_price_diffs_convert_per_token_and_skip_missing_fields(self):
        models = drift.catalog_models(JAVA)
        litellm = {
            'gpt-6-luna': {'input_cost_per_token': 1e-07, 'output_cost_per_token': 5e-07,
                           'cache_read_input_token_cost': 1e-08, 'cache_creation_input_token_cost': 1.25e-07},
            # Gemini는 gemini/ 접두사 키이고 쓰기 단가가 없어 비교하지 않는다. 출력 단가만 다르다.
            'gemini/gemini-3.8-flash': {'input_cost_per_token': 7.5e-07, 'output_cost_per_token': 4e-06,
                                        'cache_read_input_token_cost': 7.5e-08},
        }
        diffs = drift.price_diffs(models, drift.seeded_prices(SQL, NOW), litellm)
        self.assertEqual(len(diffs), 2)
        self.assertIn('`gemini/gemini-3.8-flash` output: 시드 3.75 ≠ LiteLLM 4', diffs[0])
        self.assertIn('`claude/claude-opus-5-5`: 시드 단가 없음', diffs[1])

    def test_deprecations_read_replacement_column_from_header(self):
        models = [('openai', 'gpt-6-luna'), ('openai', 'gpt-4o'), ('gemini', 'gemini-3.5-flash-lite'),
                  ('gemini', 'gemini-3.6-flash')]
        # 대체 모델 열이 마지막이 아니어도(뒤에 공지일 열) 대체 모델로 추천된 모델은 폐기 대상이 아니다.
        openai = ('<table><tr><th>Shutdown date</th><th>Affected model</th><th>Status</th>'
                  '<th>Recommended replacement</th><th>Notice date</th></tr>'
                  '<tr><td>Apr 1, 2027</td><td><code>gpt-5.4-nano</code></td><td>Deprecated</td><td>gpt-6-luna</td><td>Oct 1, 2026</td></tr>'
                  '<tr><td>Mar 1, 2027</td><td>gpt-4o</td><td>Deprecated</td><td>gpt-6-sol</td><td>Sep 1, 2026</td></tr></table>')
        self.assertEqual(drift.deprecations('openai', models, openai),
                         ['`openai/gpt-4o`: Mar 1, 2027 | gpt-4o | Deprecated | gpt-6-sol | Sep 1, 2026'])
        # 종료일과 대체 모델이 모두 미정인 모델만 제외한다.
        gemini = ('<table><tr><th>Model ID</th><th>Release date</th><th>Retirement date</th><th>Replacement model ID</th></tr>'
                  '<tr><td>gemini-3.5-flash-lite</td><td>July 21, 2026</td><td>No shutdown date announced</td><td></td></tr>'
                  '<tr><td>gemini-3.6-flash</td><td>July 21, 2026</td><td>November 19, 2026</td><td>gemini-3.8-flash</td></tr></table>')
        hits = drift.deprecations('gemini', models, gemini)
        self.assertEqual(len(hits), 1)
        self.assertIn('gemini-3.6-flash', hits[0])
        self.assertIn('표를 찾지 못함', drift.deprecations('gemini', models, '<p>moved</p>')[0])
        self.assertIn('열을 찾지 못함', drift.deprecations('gemini', models, '<table><tr><td>a</td><td>b</td></tr></table>')[0])

    def test_shutdown_without_replacement_is_reported(self):
        page = ('<table><tr><th>Model</th><th>Shutdown date</th><th>Recommended replacement</th></tr>'
                '<tr><td>gpt-4o</td><td>2026-12-01</td><td></td></tr></table>')
        self.assertEqual(len(drift.deprecations('openai', [('openai', 'gpt-4o')], page)), 1)

    def test_tables_do_not_share_column_positions_or_treat_data_as_headers(self):
        page = ('<table><tr><th>Shutdown date</th><th>Model</th><th>Recommended replacement</th></tr>'
                '<tr><td>2026-12-01</td><td>gpt-4o</td><td>No replacement available</td></tr></table>'
                '<table><tr><th>Model</th><th>Recommended replacement</th><th>Shutdown date</th></tr>'
                '<tr><td>old-model</td><td>gpt-4o</td><td>2026-12-01</td></tr></table>')
        hits = drift.deprecations('openai', [('openai', 'gpt-4o')], page)
        self.assertEqual(len(hits), 1)
        self.assertIn('No replacement available', hits[0])

    def test_gemini_official_markdown_tables(self):
        page = """
{% table %}
  * Model
  * Release date
  * Shutdown date
  * Recommended replacement
  ---
  * `gemini-current`
  * November 18, 2026
  * No shutdown date announced
  *
  ---
  * `gemini-old`
  * January 1, 2026
  * December 1, 2026
  * `gemini-current`
    (recommended upgrade)
{% /table %}
"""
        hits = drift.deprecations('gemini', [('gemini', 'gemini-current'), ('gemini', 'gemini-old')], page)
        self.assertEqual(len(hits), 1)
        self.assertIn('`gemini/gemini-old`', hits[0])
        self.assertEqual(drift.DEPRECATION_URLS['gemini'], 'https://aistudio.google.com/docs/deprecations')

    def test_unknown_table_with_catalog_model_warns_even_after_valid_table(self):
        page = ('<table><tr><th>Model</th><th>Shutdown date</th><th>Recommended replacement</th></tr></table>'
                '<table><tr><th>New layout</th></tr><tr><td>gpt-4o</td></tr></table>')
        self.assertIn('페이지 구조 변경', drift.deprecations('openai', [('openai', 'gpt-4o')], page)[0])


if __name__ == '__main__':
    unittest.main()
