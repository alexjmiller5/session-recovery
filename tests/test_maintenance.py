import pytest
from test_capture import fixture_config

from session_recovery.maintenance import maintenance


def test_pruning_is_disabled_without_explicit_configuration(tmp_path):
    c = fixture_config(tmp_path)
    with pytest.raises(ValueError, match="disabled"):
        maintenance(c, apply=True)


def test_pruning_requires_recent_restore_and_integrity_evidence(tmp_path):
    c = fixture_config(tmp_path)
    c.pruning_enabled = True
    with pytest.raises(ValueError, match="verification"):
        maintenance(c, apply=True)
