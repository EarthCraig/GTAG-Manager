"""Typed wrapper around the Google Tag Manager v2 discovery client.

Each call passes through the sliding-window rate limiter and the retry
helper from `gtm_agent.rate_limit`. HttpErrors with the "API not enabled"
fingerprint are surfaced as `ApiNotEnabledError` with the console URL the
user needs to flip on the Tag Manager API.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build, build_from_document
from googleapiclient.errors import HttpError

from gtm_agent.logging import get_logger
from gtm_agent.rate_limit import SlidingWindowLimiter, with_retry

log = get_logger(__name__)

_API_LIBRARY_URL = "https://console.cloud.google.com/apis/library/tagmanager.googleapis.com"
_API_NOT_ENABLED_REASONS = frozenset({"accessNotConfigured", "SERVICE_DISABLED"})


class ApiNotEnabledError(Exception):
    """Raised when the Tag Manager API has not been enabled on the project."""

    def __init__(self, original_message: str) -> None:
        self._original = original_message
        super().__init__(self._format())

    def _format(self) -> str:
        return (
            f"Tag Manager API is not enabled. Enable it at {_API_LIBRARY_URL} "
            f"then retry. (Original error: {self._original})"
        )

    def __str__(self) -> str:
        return self._format()


def _parse_http_error(error: HttpError) -> tuple[int | None, str | None, str]:
    resp = getattr(error, "resp", None)
    status_raw = getattr(resp, "status", None)
    try:
        status = int(status_raw) if status_raw is not None else None
    except (TypeError, ValueError):
        status = None

    content = getattr(error, "content", None)
    if isinstance(content, bytes):
        try:
            content = content.decode("utf-8")
        except UnicodeDecodeError:
            content = ""
    elif content is None:
        content = ""

    reason: str | None = None
    message = content
    if content:
        try:
            body = json.loads(content)
            err = body.get("error", {}) if isinstance(body, dict) else {}
            errs = err.get("errors") if isinstance(err, dict) else None
            if isinstance(errs, list) and errs:
                first = errs[0]
                if isinstance(first, dict):
                    reason = first.get("reason")
            if not reason and isinstance(err, dict):
                status_field = err.get("status")
                if isinstance(status_field, str):
                    reason = status_field
            if isinstance(err, dict):
                message = err.get("message") or content
        except (ValueError, TypeError):
            pass

    return status, reason, str(message)


def _is_api_not_enabled(status: int | None, reason: str | None, message: str) -> bool:
    if status != 403:
        return False
    if reason in _API_NOT_ENABLED_REASONS:
        return True
    lowered = message.lower()
    return "has not been used" in lowered or "is disabled" in lowered


class GTMClient:
    def __init__(
        self,
        credentials: Credentials,
        rate_limiter: SlidingWindowLimiter | None = None,
        *,
        discovery_doc: str | dict | None = None,
    ) -> None:
        self._credentials = credentials
        self.rate_limiter = rate_limiter if rate_limiter is not None else SlidingWindowLimiter()
        if discovery_doc is not None:
            self.service = build_from_document(discovery_doc, credentials=credentials)
        else:
            self.service = build("tagmanager", "v2", credentials=credentials, cache_discovery=False)

    def _call(self, request: Any) -> dict:
        self.rate_limiter.acquire()
        uri = getattr(request, "uri", None) or getattr(request, "_uri", None)
        log.debug("gtm_api_call", extra={"uri": uri})

        def _execute() -> dict:
            try:
                return request.execute()
            except HttpError as error:
                status, reason, message = _parse_http_error(error)
                if _is_api_not_enabled(status, reason, message):
                    raise ApiNotEnabledError(message) from error
                raise

        return with_retry(_execute)

    def _paginate(
        self,
        list_method: Callable[..., Any],
        parent: str,
        item_key: str,
    ) -> list[dict]:
        items: list[dict] = []
        page_token: str | None = None
        while True:
            kwargs: dict[str, Any] = {"parent": parent}
            if page_token:
                kwargs["pageToken"] = page_token
            response = self._call(list_method(**kwargs))
            page_items = response.get(item_key, [])
            if page_items:
                items.extend(page_items)
            page_token = response.get("nextPageToken")
            if not page_token:
                return items

    def list_accounts(self) -> list[dict]:
        items: list[dict] = []
        page_token: str | None = None
        while True:
            kwargs: dict[str, Any] = {}
            if page_token:
                kwargs["pageToken"] = page_token
            response = self._call(self.service.accounts().list(**kwargs))
            page_items = response.get("account", [])
            if page_items:
                items.extend(page_items)
            page_token = response.get("nextPageToken")
            if not page_token:
                return items

    def list_containers(self, account_path: str) -> list[dict]:
        return self._paginate(
            self.service.accounts().containers().list,
            account_path,
            "container",
        )

    def list_workspaces(self, container_path: str) -> list[dict]:
        return self._paginate(
            self.service.accounts().containers().workspaces().list,
            container_path,
            "workspace",
        )

    def list_built_in_variables(self, workspace_path: str) -> list[dict]:
        return self._paginate(
            self.service.accounts().containers().workspaces().built_in_variables().list,
            workspace_path,
            "builtInVariable",
        )

    def enable_built_in_variables(self, workspace_path: str, types: list[str]) -> dict:
        # googleapiclient accepts a list for repeated query params and emits
        # `?type=pageUrl&type=clickElement` on the wire.
        request = (
            self.service.accounts()
            .containers()
            .workspaces()
            .built_in_variables()
            .create(parent=workspace_path, type=types)
        )
        return self._call(request)

    def list_variables(self, workspace_path: str) -> list[dict]:
        return self._paginate(
            self.service.accounts().containers().workspaces().variables().list,
            workspace_path,
            "variable",
        )

    def list_triggers(self, workspace_path: str) -> list[dict]:
        return self._paginate(
            self.service.accounts().containers().workspaces().triggers().list,
            workspace_path,
            "trigger",
        )

    def list_tags(self, workspace_path: str) -> list[dict]:
        return self._paginate(
            self.service.accounts().containers().workspaces().tags().list,
            workspace_path,
            "tag",
        )

    def create_variable(self, workspace_path: str, body: dict) -> dict:
        request = (
            self.service.accounts()
            .containers()
            .workspaces()
            .variables()
            .create(parent=workspace_path, body=body)
        )
        return self._call(request)

    def create_trigger(self, workspace_path: str, body: dict) -> dict:
        request = (
            self.service.accounts()
            .containers()
            .workspaces()
            .triggers()
            .create(parent=workspace_path, body=body)
        )
        return self._call(request)

    def create_tag(self, workspace_path: str, body: dict) -> dict:
        request = (
            self.service.accounts()
            .containers()
            .workspaces()
            .tags()
            .create(parent=workspace_path, body=body)
        )
        return self._call(request)

    def update_variable(self, path: str, body: dict) -> dict:
        request = (
            self.service.accounts()
            .containers()
            .workspaces()
            .variables()
            .update(path=path, body=body)
        )
        return self._call(request)

    def update_trigger(self, path: str, body: dict) -> dict:
        request = (
            self.service.accounts()
            .containers()
            .workspaces()
            .triggers()
            .update(path=path, body=body)
        )
        return self._call(request)

    def update_tag(self, path: str, body: dict) -> dict:
        request = (
            self.service.accounts().containers().workspaces().tags().update(path=path, body=body)
        )
        return self._call(request)

    def create_version(self, workspace_path: str, body: dict) -> dict:
        # GTM v2 returns a `containerVersionCreationResult`; the actual
        # version sits under `.containerVersion`.
        request = (
            self.service.accounts()
            .containers()
            .workspaces()
            .create_version(path=workspace_path, body=body)
        )
        result = self._call(request)
        return result.get("containerVersion", result)

    def publish_version(self, version_path: str) -> dict:
        request = self.service.accounts().containers().versions().publish(path=version_path)
        return self._call(request)
