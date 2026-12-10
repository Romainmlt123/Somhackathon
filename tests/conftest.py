import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

# Tests sur simulateur : temps réel, de quelques secondes à plusieurs minutes chacun.
LENTS = {"test_body.py", "test_rules.py", "test_wolf.py", "test_carte.py"}


def pytest_configure(config):
    config.addinivalue_line("markers", "lent: test sur simulateur en temps réel (exclure avec -m 'not lent')")


def pytest_collection_modifyitems(config, items):
    for item in items:
        if item.path.name in LENTS:
            item.add_marker(pytest.mark.lent)
