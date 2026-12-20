"""Cookidoo rejects PATCH bodies that mix field groups (since ~2026-12-08).

Every write path (create, update, customize) must send one PATCH per group
from PATCH_FIELD_GROUPS, and honour the 429 "retry in N seconds" limit.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import cookidoo_service
from cookidoo_service import (
    PATCH_FIELD_GROUPS,
    CookidooService,
    PatchGroupError,
    _build_recipe_payload,
    split_patch_body,
)
from schemas import CustomRecipe

_GROUP_OF = {k: g for g in PATCH_FIELD_GROUPS for k in g}


def assert_single_group(body: dict) -> None:
    groups = {_GROUP_OF.get(k, (k,)) for k in body}
    assert len(groups) == 1, f"PATCH mixes field groups: {sorted(body)}"


def _svc() -> CookidooService:
    svc = CookidooService("e@example.com", "pw")
    svc._api_client = SimpleNamespace(  # type: ignore[assignment]
        localization=SimpleNamespace(url="https://cookidoo.be/foo/bar", language="nl-BE"),
        remove_custom_recipe=None,
    )
    svc._session = SimpleNamespace()  # type: ignore[assignment]
    return svc


def _full_body() -> dict:
    return _build_recipe_payload(
        name="R",
        ingredients=["100 g water"],
        steps=["Water into the mixing bowl."],
        servings=2,
        prep_time_seconds=60,
        total_time_seconds=180,
        hints=["h"],
    )


def test_split_covers_every_key_once_in_group_order() -> None:
    body = _full_body()
    chunks = split_patch_body(body)
    for c in chunks:
        assert_single_group(c)
    merged = {k: v for c in chunks for k, v in c.items()}
    assert merged == body
    assert [next(iter(c)) for c in chunks] == [
        "name", "tools", "yield", "ingredients", "instructions",
        "hints", "workStatus", "recipeMetadata", "image",
    ]
    assert set(chunks[2]) == {"yield", "prepTime", "cookTime", "totalTime"}


def test_unknown_key_goes_alone() -> None:
    chunks = split_patch_body({"name": "x", "newField": 1})
    assert chunks == [{"name": "x"}, {"newField": 1}]


async def test_create_sends_one_group_per_patch(monkeypatch) -> None:
    monkeypatch.setattr(cookidoo_service.asyncio, "sleep", _no_sleep)
    patches: list[dict] = []

    async def fake(self, method, url, *, json_body=None, accept="application/json"):
        if method == "POST":
            return 200, '{"recipeId": "01NEW"}'
        patches.append(json_body)
        return 204, ""

    svc = _svc()
    svc._authed_request = fake.__get__(svc, CookidooService)  # type: ignore[assignment]
    rid = await svc.create_custom_recipe("R", ["100 g water"], ["Mix."], hints=["h"])
    assert rid == "01NEW"
    assert len(patches) == len(PATCH_FIELD_GROUPS)
    for p in patches:
        assert_single_group(p)


async def test_update_sends_one_group_per_patch() -> None:
    patches: list[dict] = []

    async def fake(self, method, url, *, json_body=None, accept="application/json"):
        patches.append(json_body)
        return 200, "{}"

    svc = _svc()
    svc._authed_request = fake.__get__(svc, CookidooService)  # type: ignore[assignment]
    await svc.update_custom_recipe(
        "01ABC",
        CustomRecipe(name="R", ingredients=["x"], steps=["y"], servings=1,
                     prep_time=1, total_time=1, hints=["h"]),
    )
    assert patches
    for p in patches:
        assert_single_group(p)


async def test_429_waits_and_retries(monkeypatch) -> None:
    slept: list[float] = []

    async def fake_sleep(s):
        slept.append(s)

    monkeypatch.setattr(cookidoo_service.asyncio, "sleep", fake_sleep)
    responses = iter([(429, "Too many requests, retry in 7 seconds"), (204, "")])

    async def fake(self, method, url, *, json_body=None, accept="application/json"):
        return next(responses)

    svc = _svc()
    svc._authed_request = fake.__get__(svc, CookidooService)  # type: ignore[assignment]
    await svc._patch_in_groups("u", {"name": "x"})
    assert slept == [7.0]


async def test_failure_names_failed_and_applied_groups() -> None:
    async def fake(self, method, url, *, json_body=None, accept="application/json"):
        return (400, "Sorry") if "ingredients" in json_body else (204, "")

    svc = _svc()
    svc._authed_request = fake.__get__(svc, CookidooService)  # type: ignore[assignment]
    with pytest.raises(PatchGroupError) as ei:
        await svc._patch_in_groups("u", {"name": "x", "tools": ["TM7"], "ingredients": []})
    assert ei.value.failed == ["ingredients"]
    assert ei.value.applied == [["name"], ["tools"]]


async def _no_sleep(_s):
    return None
