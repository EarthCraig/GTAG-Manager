from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.integration


@pytest.mark.skipif(
    not os.environ.get("GTM_TEST_TOKEN") or not os.environ.get("GTM_TEST_CONTAINER"),
    reason="Requires GTM_TEST_TOKEN and GTM_TEST_CONTAINER for live API access.",
)
def test_round_trip_apply_and_cleanup() -> None:
    """Round-trip: load a small spec, plan, apply, verify, then delete what we created.

    Manual flow this test will eventually automate:
      1. Build GTMClient from GTM_TEST_TOKEN credentials.
      2. Resolve workspace path from GTM_TEST_CONTAINER.
      3. compare(spec, fetch_state(...)) -> Plan
      4. Applier(client, plan, spec).apply(workspace_path) -> ApplyResult
      5. Re-fetch state; assert created resources are present.
      6. Delete created resources to leave the test workspace clean.
      7. Optionally exercise publisher.publish() against a throwaway version,
         then revert by re-publishing the previous version.
    """
    pytest.skip("Integration round-trip not yet implemented; run manually for DoD.")
