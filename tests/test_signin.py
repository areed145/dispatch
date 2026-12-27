"""Who a request is from: a caller's own token, a person's sign-in, or the shared token that says nothing."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm
from pydantic import ValidationError

from dispatch.app import create_app
from dispatch.bus import MemoryBus
from dispatch.db import Database
from dispatch.mcp_server import build_server
from dispatch.service import DispatchService
from dispatch.signin import SignIn, SignInConfig, SignInError

from .conftest import config

ISSUER = "https://id.example.net"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)
LEAK = {"process": "triage", "title": "Leak"}
CALLERS = [{"name": "agent:seer", "token": "seer-t"}, {"name": "service:conn", "token": "conn-t", "may": []}]
SIGN_IN = {"issuer": ISSUER, "audience": ["conn"], "roles": {"house": ["ops"]}}


def signed(name: str | None = "bea", key: Any = KEY, kid: str = "k1", alg: str = "RS256", **over: Any) -> str:
    t = int(time.time())
    claims: dict[str, Any] = {"iss": ISSUER, "aud": "conn", "sub": f"id-{name}", "iat": t, "exp": t + 3600,
                              "preferred_username": name, "groups": ["house"]} | over
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm=alg, headers={"kid": kid})


class Provider:
    """Pocket ID's two public documents, and how often they were read."""

    def __init__(self) -> None:
        self.reads, self.down, self.issuer = 0, False, ISSUER

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down")
        if request.url.path == "/.well-known/openid-configuration":
            self.reads += 1
            return httpx.Response(200, json={"issuer": self.issuer, "jwks_uri": f"{ISSUER}/jwks.json"})
        return httpx.Response(200, json={"keys": [json.loads(RSAAlgorithm.to_jwk(KEY.public_key())) | {"kid": "k1"},
                                                  {"kty": "AKP", "kid": "future"}]})


@pytest.fixture
def provider() -> Provider:
    return Provider()


Client = Callable[..., TestClient]


@pytest.fixture
def client(provider: Provider) -> Iterator[Client]:
    made: list[TestClient] = []

    def make(sign_in: dict[str, Any] | None = SIGN_IN, **http: Any) -> TestClient:
        cfg = config(http={"token": "shared", "callers": CALLERS} | http, sign_in=sign_in)
        svc = DispatchService(cfg, Database("memory"), MemoryBus("dispatch", "lake"))
        c = TestClient(create_app(cfg, svc, transport=httpx.MockTransport(provider)))
        c.__enter__()
        made.append(c)
        return c

    yield make
    for c in made:
        c.__exit__(None, None, None)


def as_(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def start(c: TestClient, token: str = "seer-t", **body: Any) -> httpx.Response:
    return c.post("/cases", headers=as_(token), json=LEAK | body)


def task_of(c: TestClient) -> str:
    return str(start(c).json()["tasks"][0]["id"])


def test_a_signed_in_person_works_as_themselves(client: Client, provider: Provider) -> None:
    c = client()
    bea = as_(signed())
    assert c.get("/api/me", headers=bea).json() == {"name": "bea", "kind": "person", "roles": ["ops"], "may": ["work"]}
    tid = task_of(c)
    assert [t["id"] for t in c.get("/work", headers=bea).json()] == [tid]
    # roles come from the sign-in alone: adam has ops in the config, but not in his groups
    assert c.get("/work", headers=as_(signed("adam", groups=["guests"])), params={"for": "adam"}).json() == []
    assert len(c.get("/work", headers=bea, params={"for": "adam"}).json()) == 1  # for someone else, the config is all there is
    assert c.post(f"/tasks/{tid}/claim", headers=bea, json={}).json()["assignee"] == "bea"
    c.post(f"/tasks/{tid}/complete", headers=bea, json={})
    case = c.get("/cases", headers=bea).json()[0]["id"]
    assert [h["actor"] for h in c.get(f"/cases/{case}", headers=bea).json()["history"]][0] == "agent:seer"
    assert "bea" in {h["actor"] for h in c.get(f"/cases/{case}", headers=bea).json()["history"]}
    assert provider.reads == 1  # the keys are kept


def test_a_rota_still_decides_a_role_a_group_gives(provider: Provider) -> None:
    cfg = config(sign_in=SIGN_IN, on_call={"rotas": {"ops": [{"people": ["kim"]}]}})
    svc = DispatchService(cfg, Database("memory"), MemoryBus("dispatch", "lake"))
    with TestClient(create_app(cfg, svc, transport=httpx.MockTransport(provider))) as c:
        assert c.get("/api/me", headers=as_(signed())).json()["roles"] == []
        assert c.get("/api/me", headers=as_(signed("kim", groups=[]))).json()["roles"] == ["ops"]


def test_nobody_acts_as_someone_else(client: Client) -> None:
    c = client()
    tid = task_of(c)
    case = c.get("/cases", headers=as_("conn-t")).json()[0]["id"]
    ends = "2099-01-01T00:00:00Z"
    for method, path, body in [
        ("POST", "/cases", LEAK | {"actor": "adam"}),
        ("PATCH", f"/cases/{case}", {"actor": "adam", "priority": "low"}),
        ("POST", f"/cases/{case}/accept", {"person": "adam"}),
        ("POST", f"/cases/{case}/decline", {"by": "adam"}),
        ("POST", f"/cases/{case}/merge", {"by": "adam", "into": "x"}),
        ("POST", f"/cases/{case}/message", {"name": "cleared", "actor": "adam"}),
        ("POST", "/api/on-call/overrides", {"role": "ops", "person": "adam", "by": "adam", "ends": ends}),
        ("DELETE", "/api/on-call/overrides/x?by=adam", None),
        ("POST", f"/tasks/{tid}/claim", {"person": "adam"}),
        ("POST", f"/tasks/{tid}/release", {"person": "adam"}),
        ("POST", f"/tasks/{tid}/handoff", {"by": "adam", "person": "bea"}),
        ("POST", f"/tasks/{tid}/complete", {"by": "adam"}),
    ]:
        for token, name in ((signed(), "bea"), ("seer-t", "agent:seer")):
            r = c.request(method, path, headers=as_(token), json=body)
            assert (r.status_code, r.json()["detail"]) == (403, f"this token is {name}'s, so it can't act as adam"), path
        assert c.request(method, path, headers=as_("conn-t"), json=body).json()["detail"] == "service:conn may only read"
        assert c.request(method, path, headers=as_("shared"), json=body).status_code == 403


def test_triage_and_the_rota_are_a_persons(client: Client) -> None:
    c = client(callers=[*CALLERS, {"name": "service:bot", "token": "bot-t"}])
    svc: DispatchService = c.app.state.service  # type: ignore[attr-defined]
    case = asyncio.run(svc.start_case("triage", "Freezer warm", triage=True))
    on = {"role": "ops", "person": "adam", "ends": "2099-01-01T00:00:00Z"}
    o = c.post("/api/on-call/overrides", headers=as_(signed()), json=on).json()
    assert o["by"] == "bea"
    for token in ("seer-t", "bot-t"):
        assert c.post(f"/cases/{case.id}/accept", headers=as_(token), json={}).status_code == 409
        assert c.post("/api/on-call/overrides", headers=as_(token), json=on).status_code == 409
        assert c.delete(f"/api/on-call/overrides/{o['id']}", headers=as_(token)).status_code == 409
    assert c.post(f"/cases/{case.id}/accept", headers=as_(signed()), json={}).json()["triage"] == "accepted"


def test_without_sign_in_the_shared_token_names_its_actor_as_before(client: Client) -> None:
    c = client(sign_in=None)
    assert start(c, "shared").json()["history"][0]["actor"] == "api"
    [task] = c.get("/work", headers=as_("shared"), params={"for": "adam"}).json()
    assert c.get("/work", headers=as_("shared")).status_code == 422
    assert c.post(f"/tasks/{task['id']}/claim", headers=as_("shared"), json={}).status_code == 422
    assert c.post(f"/tasks/{task['id']}/claim", headers=as_("shared"), json={"person": "adam"}).json()["assignee"] == "adam"
    assert start(c).json()["history"][0]["actor"] == "agent:seer"
    assert c.get("/cases").status_code == 401
    assert c.get("/cases", headers=as_(signed())).status_code == 401


def test_with_nothing_configured_everything_is_open(client: Client) -> None:
    c = client(sign_in=None, token=None, callers=[])
    assert c.post("/cases", json=LEAK).status_code == 201


def _hmac_with_the_public_key() -> str:
    pem = KEY.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    head, body, _ = signed().split(".")
    import base64
    import hashlib
    import hmac

    head = base64.urlsafe_b64encode(b'{"alg":"HS256","kid":"k1"}').rstrip(b"=").decode()
    mac = hmac.new(pem, f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}." + base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


@pytest.mark.parametrize("token", [
    signed(exp=int(time.time()) - 3600), signed(aud="another-app"), signed(iss="https://evil.example"), signed(key=OTHER),
    signed(kid="nope"), signed(None), signed("agent:seer"), signed("service:conn"), signed(sub=None), signed(exp=None),
    _hmac_with_the_public_key(), jwt.encode({"sub": "x"}, None, algorithm="none", headers={"kid": "k1"}), "garbage", "",
], ids=["expired", "audience", "issuer", "signature", "unknown key", "no name", "agent name", "service name", "no sub",
        "no expiry", "hmac", "unsigned", "garbage", "empty"])
def test_a_token_that_proves_nothing_is_refused(client: Client, token: str) -> None:
    assert client().get("/cases", headers=as_(token)).status_code == 401


def test_a_provider_that_is_down_or_wrong_lets_nobody_in(
    client: Client, provider: Provider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("dispatch.id_token.RETRY", 0)
    c = client()
    provider.down = True
    assert c.get("/cases", headers=as_(signed())).status_code == 503
    assert c.get("/cases", headers=as_("seer-t")).status_code == 200  # others don't need it
    provider.down, provider.issuer = False, "https://evil.example"
    assert c.get("/cases", headers=as_(signed())).status_code == 503
    provider.issuer = ISSUER
    assert c.get("/cases", headers=as_(signed())).status_code == 200
    provider.down = True
    assert c.get("/cases", headers=as_(signed())).status_code == 200  # the keys are kept
    reads = provider.reads
    assert c.get("/cases", headers=as_(signed(kid="nope"))).status_code == 401
    assert provider.reads == reads  # and made-up key ids don't make Dispatch ask again and again


@pytest.mark.parametrize("doc", [[], {"issuer": ISSUER}, {"issuer": ISSUER, "jwks_uri": f"{ISSUER}/odd"}])
def test_an_odd_provider_is_a_503(client: Client, doc: Any) -> None:
    cfg = config(sign_in=SIGN_IN)
    odd = httpx.MockTransport(lambda q: httpx.Response(200, json={"keys": ["x"]} if q.url.path == "/odd" else doc))
    with TestClient(create_app(cfg, DispatchService(cfg, Database("memory"), MemoryBus("dispatch", "lake")), transport=odd)) as c:
        assert c.get("/cases", headers=as_(signed())).status_code == 503


async def test_a_known_key_never_waits_and_a_withdrawn_one_stops_counting(monkeypatch: pytest.MonkeyPatch) -> None:
    provider, slow = Provider(), asyncio.Event()

    async def answer(request: httpx.Request) -> httpx.Response:
        if provider.down:
            await slow.wait()
        return provider(request)

    s = SignIn(SignInConfig.model_validate(SIGN_IN), httpx.MockTransport(answer))
    assert (await s.person(signed())).name == "bea"
    provider.down = True
    monkeypatch.setattr("dispatch.id_token.REFETCH", 0)
    s.provider._next = 0
    stuck = asyncio.create_task(s.person(signed(kid="made-up")))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert s.provider._lock.locked()
    assert (await asyncio.wait_for(s.person(signed()), 1)).name == "bea"
    slow.set()
    with pytest.raises(HTTPException):
        await stuck
    s.provider._read = s.provider._next = float("-inf")  # an hour on, still down: the keys it has go on working
    assert (await s.person(signed())).name == "bea"
    provider.down, s.provider._next = False, 0
    monkeypatch.setattr(RSAAlgorithm, "to_jwk", lambda key: "{\"kty\": \"AKP\"}")  # withdrawn
    with pytest.raises(SignInError):
        await s.person(signed())


def test_an_unset_shared_token_is_an_error_not_an_open_door(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPATCH_T", "s3")
    assert config(http={"token": "${DISPATCH_T}"}).http.token == "s3"
    monkeypatch.delenv("DISPATCH_T")
    with pytest.raises(ValidationError, match="isn't set"):
        config(http={"token": "${DISPATCH_T}"})
    with pytest.raises(ValidationError, match="needs a name"):
        config(http={"callers": [{"name": " ", "token": "x"}]})


def test_tokens_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEER_T", "s3")
    monkeypatch.delenv("MISSING_T", raising=False)
    cfg = config(http={"callers": [{"name": "agent:seer", "token": "${SEER_T}"}, {"name": "agent:x", "token": "${MISSING_T}"}]})
    assert [c.token for c in cfg.http.callers] == ["s3", None]
    for same in ([CALLERS[0], CALLERS[0] | {"token": "other"}], [CALLERS[0], CALLERS[1] | {"token": "seer-t"}]):
        with pytest.raises(ValidationError, match="same"):
            config(http={"callers": same})


async def test_over_mcp_http_an_agent_needs_its_own_token() -> None:
    cfg = config(http={"callers": [*CALLERS, {"name": "adam", "token": "adam-t"}]})
    svc = DispatchService(cfg, Database("memory"), MemoryBus("dispatch", "lake"))
    app = build_server(svc).http_app(stateless_http=True, json_response=True)

    async def call(token: str, tool: str = "start_case", **args: Any) -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1") as http:
            return await http.post("/mcp", headers=as_(token) | {"Accept": "application/json, text/event-stream"}, json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}})

    async with app.router.lifespan_context(app):
        for bad in ("nope", "adam-t"):  # a person's own token isn't an agent's
            assert (await call(bad, "queues")).status_code == 401
        ok = await call("seer-t", **LEAK)
        assert ok.status_code == 200 and not ok.json()["result"].get("isError"), ok.text
        tid = svc.work_for("adam")[0].id
        assert (await call("seer-t", "claim_task", task_id=tid, person="adam")).json()["result"]["isError"]
        assert not (await call("seer-t", "claim_task", task_id=tid, person="agent:seer")).json()["result"].get("isError")
        case = await svc.start_case("triage", "Warm", triage=True)
        for who in ("adam", "agent:seer"):
            assert (await call("seer-t", "accept_case", case_id=case.id, person=who)).json()["result"]["isError"]
        assert (await call("conn-t", **LEAK)).json()["result"]["isError"]
    assert svc.task(tid).assignee == "agent:seer" and len(svc.cases()) == 2


def test_a_role_lets_a_person_change_who_hears(client: Client) -> None:
    rule = {"trigger": "gone", "to": "ops"}
    for setup, status in (([], 403), (["ops"], 422)):  # let in, and told that there is no such trigger
        c = client(SIGN_IN | {"setup": setup})
        c.headers["Authorization"] = f"Bearer {signed()}"
        assert c.put("/api/recipients/front-door", json=rule).status_code == status
        assert ("setup" in c.get("/api/me").json()["may"]) == bool(setup)


def test_an_agent_cant_be_given_setup() -> None:
    with pytest.raises(ValidationError, match="is an agent"):
        config(http={"callers": [{"name": "agent:seer", "token": "t", "may": ["work", "setup"]}]})


def test_an_agents_token_keeps_a_draft_of_a_process_and_nothing_more(client: Client) -> None:
    boss = {"name": "service:setup", "token": "setup-t", "may": ["work", "setup"]}
    c = client(callers=[*CALLERS, {"name": "agent:reader", "token": "reader-t", "may": []}, boss])
    of = {"processes": {"watch": {"steps": [{"name": "look", "role": "ops", "sla": "2h"}]}}}
    assert c.put("/api/setups/lake", json=of, headers={"Authorization": "Bearer setup-t"}).status_code == 200
    url, steps = "/api/processes/watch?version=0", [{"name": "look", "role": "ops", "sla": "1h"}]

    def put(token: str, stage: str, more: str = "") -> int:
        return c.put(url + more, json={"steps": steps, "stage": stage}, headers={"Authorization": f"Bearer {token}"}).status_code

    assert put("seer-t", "on") == put("seer-t", "on", "&dry_run=true") == 403
    assert put("reader-t", "draft") == put("conn-t", "draft") == put(signed(), "draft") == 403, "only an agent needs no setup"
    assert put("seer-t", "draft", "&by=adam") == 403
    assert put("seer-t", "draft") == 200
    kept = c.get("/api/processes/watch", headers={"Authorization": "Bearer seer-t"}).json()
    assert kept["draft"]["by"] == "agent:seer" and kept["changed"] is None
    assert c.delete(url, headers={"Authorization": "Bearer seer-t"}).status_code == 403
