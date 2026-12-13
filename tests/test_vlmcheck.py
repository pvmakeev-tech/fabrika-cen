"""Pure-function tests for the AI double-check (no models, no photos needed)."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from fabrika import vlmcheck as V


def test_price_parsing():
    assert V.P('199,99 ₽') == 199.99
    assert V.P('1 299.90') == 1299.9
    assert V.P('') is None and V.P(None) is None and V.P('0') is None


def test_pairs():
    assert V.pair_fab({'price': 99.99, 'old': 129.99}) == (129.99, 99.99)
    assert V.pair_fab({'price': 99.99}) == (99.99, None)
    assert V.pair_ai({'price': '99.99', 'old_price': '129.99'}) == (129.99, 99.99)
    assert V.pair_ai({'price': '129.99', 'old_price': '99.99'}) == (129.99, 99.99)


def test_parse_model_output():
    assert V.parse('```json\n{"name":"x","price":"12.50","old_price":""}\n```')['price'] == '12.50'
    assert V.parse('no json here') == {}


def test_disabled_by_env(monkeypatch):
    monkeypatch.setenv('FABRIKA_VLM', '0')
    assert V.enabled() is False
