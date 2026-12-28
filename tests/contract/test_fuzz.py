"""Send generated requests to every operation in Prune's API spec and look for crashes and wrong shapes.

Rules from the brief: account B only, at most 1 request a second, few examples, and tell your mentor before the first
run. So this needs PRUNE_FUZZ_OK=1. It uses B's limited `ci` key, which may not change account-wide settings.

    PRUNE_FUZZ_OK=1 pytest -m fuzz
"""

from __future__ import annotations

import os
from typing import Any

import pytest
import requests
import schemathesis
from hypothesis import HealthCheck, Phase, settings
from schemathesis.checks import not_a_server_error, response_schema_conformance
from schemathesis.core.failures import FailureGroup

from prune_qa.client import PruneClient
from prune_qa.config import PruneConfig
from prune_qa.setup_checks import SetupError, real_providers

pytestmark = [pytest.mark.fuzz, pytest.mark.slow]

EXAMPLES = int(os.getenv("PRUNE_FUZZ_EXAMPLES") or 8)
AUTH_HEADERS = {"authorization", "x-prune-key", "x-api-key"}

# Operations we do not fuzz, with the reason. Everything else in the live spec is included, also new operations.
SKIPPED = {
    ("POST", "/v1/auth/keys"): "for Prune operators only, needs an admin secret",
    ("POST", "/v1/batches/webhook"): "for Prune operators only, signed by the provider",
    ("PUT", "/v1/auth/provider-keys"): "would replace B's mock address if Prune wrongly allowed it",
    ("DELETE", "/v1/auth/provider-keys/{provider}"): "would delete B's mock address if Prune wrongly allowed it",
    ("POST", "/v1/auth/provider-keys/{provider}/rotate"): "would change B's mock address if Prune wrongly allowed it",
}


@pytest.fixture(scope="session")
def fuzz_allowed(config: PruneConfig) -> None:
    if not config.fuzz_ok:
        pytest.skip("Tell your mentor first, then set PRUNE_FUZZ_OK=1")


@pytest.fixture(scope="session")
def api_schema(config: PruneConfig, fuzz_allowed: None) -> Any:
    response = requests.get(config.base_url + "/openapi.json", timeout=60)
    response.raise_for_status()
    return schemathesis.openapi.from_dict(response.json())


@pytest.fixture(scope="session")
def b_has_no_real_keys(fuzz_allowed: None, client_b_admin: PruneClient) -> None:
    """If B had a real provider key, generated prompts would spend real money."""
    response = client_b_admin.get("/v1/auth/provider-keys")
    response.raise_for_status()
    if real := real_providers(response.json()):
        raise SetupError(f"Account B has real provider keys ({', '.join(real)}). Remove them before fuzzing.")


# Schemathesis reads filters from this object and ignores any set inside the fixture.
schema = schemathesis.pytest.from_fixture("api_schema")
for _method, _path in SKIPPED:
    schema = schema.exclude(method=_method, path=_path)


@schema.parametrize()
@settings(max_examples=EXAMPLES, deadline=None, database=None,
          # Not `explicit`: Schemathesis uses it to try methods the spec doesn't list, such as TRACE.
          # Not `shrink`: it would send many extra requests after a failure.
          phases=[Phase.generate],
          suppress_health_check=list(HealthCheck))
def test_operation(case: schemathesis.Case, b_has_no_real_keys: None, fuzz_client: PruneClient) -> None:
    operation = (case.operation.method.upper(), case.operation.path)
    # Checked again here, because a filter that silently stops working could change B's settings.
    assert operation not in SKIPPED and case.method.upper() == operation[0], f"must not be sent: {case.method} {operation}"
    request = requests.Request(**case.as_transport_kwargs(base_url="http://placeholder")).prepare()
    headers = {k: v for k, v in request.headers.items() if k.lower() not in AUTH_HEADERS | {"content-length"}}
    body = request.body.encode() if isinstance(request.body, str) else request.body
    response = fuzz_client.request(request.method, request.path_url, content=body, headers=headers)
    # The spec only documents 200 and 422, so other 4xx codes are fine. Crashes and wrong shapes are not.
    problems = None
    try:
        case.validate_response(response, checks=[not_a_server_error, response_schema_conformance])
    except FailureGroup as group:
        problems = "; ".join(f"{failure.title}: {failure.message}".splitlines()[0].strip(": ") for failure in group.exceptions)
    request_id = response.headers.get("x-request-id", "none in the response")
    assert not problems, f"{operation[0]} {operation[1]} returned HTTP {response.status_code}. {problems}. Request ID: {request_id}"
