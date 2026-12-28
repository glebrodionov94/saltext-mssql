"""Do not discard an independently confirmed commit on cleanup failure."""
import pytest
from saltext.mssql.utils._agent_state import apply_agent_state


@pytest.mark.parametrize("committed,test,keep", [(True, False, True), (False, False, False),
                                                (True, True, False), (1, False, False)])
def test_failed_cleanup(committed, test, keep):
    delta = {"enabled": {"old": False, "new": True}}
    reply = dict(result=False, status="partial", comment="Cleanup failed", phase="close", changes=delta, committed=committed,
                 error="Cleanup failed")
    result = apply_agent_state("night", lambda **kw: reply, {"test": test}, "present")
    assert result["result"] is False
    assert result["changes"] == (delta if keep else {})
