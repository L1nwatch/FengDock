"""MCP OAuth, Fire HTTP and browser tests using the same temporary database."""

import asyncio
import json
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from mcp.server.fastmcp.exceptions import ToolError
from playwright.sync_api import expect, sync_playwright

from test_mcp_server import _load_mcp_app
from vendor.fire.app import db, main as fire


FILL = {
    "holding_name": "WS-TFSA-VFV", "cash_name": "WS-TFSA-CASH", "side": "BUY", "quantity": 4,
    "average_price": 100.25, "net_amount": 401.00, "currency": "CAD",
    "filled_at": "2026-06-01T10:15:00-04:00", "source": "wealthsimple",
    "idempotency_key": "demo-fill-001", "expected_revision": "r1",
}


@pytest.fixture
def portfolio(tmp_path, monkeypatch):
    path = tmp_path / "fire.sqlite3"
    monkeypatch.setenv("FIRE_DATABASE_PATH", str(path))
    monkeypatch.setattr(fire, "connect", lambda: db.connect(path))
    module = _load_mcp_app(tmp_path, monkeypatch)
    provider = module.provider
    read = provider._issue_tokens("test", ["fengdock:read"], "owner", provider.resource_url)
    write = provider._issue_tokens("test", provider.scopes, "owner", provider.resource_url)
    with TestClient(fire.app) as web, TestClient(module.app, base_url="https://watch0.top") as client:
        state = web.get("/api/portfolio").json()
        state["snapshots"].append({
            "id": "today", "date": "CURRENT", "currency": "CAD",
            "items": [
                {"id": "vfv", "type": "ETF", "name": "WS-TFSA-VFV", "symbol": "VFV.TO",
                 "shares": 10, "costBasis": 120, "unitPrice": 130},
                {"id": "cash", "type": "Cash", "amount": 2000, "name": "WS-TFSA-CASH"},
            ],
        })
        assert web.put("/api/portfolio", json=state).json() == {"ok": True, "revision": "r1"}

        def call(name="get_portfolio", args=None, *, read_only=False, error=None):
            token = read if read_only else write
            response = client.post(
                "/mcp",
                headers={"Authorization": f"Bearer {token.access_token}", "Accept": "application/json, text/event-stream"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": name, "arguments": args or {}}},
            )
            assert response.status_code == 200
            result = response.json()["result"]
            if error:
                assert result["isError"] and error in result["content"][0]["text"], result
                return
            assert not result["isError"], result
            return result["structuredContent"]

        yield web, call


def test_trade_fails_without_oauth_context(tmp_path, monkeypatch):
    monkeypatch.setenv("FIRE_DATABASE_PATH", str(tmp_path / "unused.sqlite3"))
    module = _load_mcp_app(tmp_path, monkeypatch)
    with pytest.raises(ToolError, match="OAuth access token"):
        asyncio.run(module.record_portfolio_trade(**FILL, dry_run=False))


def test_read_preview_commit_and_stale_web_put(portfolio):
    web, call = portfolio
    initial = web.get("/api/portfolio").json()
    first = call(read_only=True)
    assert first == call(args={"snapshot_date": "CURRENT"})
    assert first["revision"] == initial["revision"] == "r1"
    assert first["snapshots"][0]["items"] == initial["snapshots"][0]["items"]
    limited = call(args={"items_per_snapshot": 1})
    assert limited["snapshots"][0]["resultInfo"] == {"availableItems": 2, "returnedItems": 1}
    assert call(args={"snapshot_date": "2026-01-01"})["snapshots"] == []
    assert first["snapshots"][0]["items"][0]["holding_id"] == "vfv"
    assert "account_id" not in first["snapshots"][0]["items"][0]
    assert first["snapshots"][0]["items"][0]["name"] == FILL["holding_name"]

    post = {**FILL, "dry_run": False}
    for args in (FILL, post):
        call("record_portfolio_trade", args, read_only=True, error="fengdock:write")
    preview = call("record_portfolio_trade", FILL)
    assert preview["dry_run"] and preview["trade_id"] is None
    assert web.get("/api/portfolio").json() == initial
    result = call("record_portfolio_trade", post)
    assert result["trade_id"] and result["revision"] == "r2"
    assert result["after"] == preview["after"]
    assert result["after"]["cash_balance"] == "1599"
    assert result["after"]["total_cost"] == "1601"
    assert call("record_portfolio_trade", post) == {**result, "replayed": True}
    call("record_portfolio_trade", {**post, "quantity": 5}, error="idempotency_key")
    assert web.put("/api/portfolio", json=initial).status_code == 409
    assert web.put("/api/portfolio", json={"snapshots": initial["snapshots"]}).status_code == 409
    latest = web.get("/api/portfolio").json()
    assert call()["snapshots"][0]["items"] == latest["snapshots"][0]["items"]
    holding, cash = latest["snapshots"][0]["items"]
    assert (holding["id"], holding["shares"], holding["unitPrice"], holding["totalCost"]) == ("vfv", 14, 130, "1601")
    assert cash["amount"] == 1599
    holding["notes"] = "web edit"
    assert web.put("/api/portfolio", json=latest).json()["revision"] == "r3"
    call("record_portfolio_trade", {**post, "expected_revision": "r2", "idempotency_key": "different"},
         error="revision conflict")
    assert call()["snapshots"][0]["items"][0] == holding
    assert call()["revision"] == "r3"
    assert call("record_portfolio_trade", post)["trade_id"] == result["trade_id"]


def test_mcp_errors_and_decimal_strings(portfolio):
    web, call = portfolio
    for changes, message in [
        ({"cash_name": None}, "cash_name"),
        ({"holding_name": "WS-TFSA"}, "exactly one CURRENT holding"),
        ({"symbol": "VFV"}, "Ticker differs"),
        ({"net_amount": 3000}, "Insufficient cash"),
        ({"side": "SELL", "quantity": 11}, "Insufficient shares"),
        ({"currency": "USD"}, "exactly one CURRENT holding"),
        ({"filled_at": "2026-02-31T10:15:00Z"}, "Invalid completed fill"),
    ]:
        call("record_portfolio_trade", {**FILL, "dry_run": False, **changes}, error=message)
    assert web.get("/api/portfolio").json()["revision"] == "r1"
    receipt = call("record_portfolio_trade", {
        **FILL, "dry_run": False, "quantity": "0.012345678901", "net_amount": "1.250000000001",
    })
    assert receipt["after"]["shares"] == "10.012345678901"
    assert receipt["after"]["cash_balance"] == "1998.749999999999"


def test_name_only_preview_and_post_without_account_id(portfolio):
    web, call = portfolio
    args = {**FILL, "holding_name": "ws-tfsa-vfv", "cash_name": "Ws-Tfsa-Cash"}
    preview = call("record_portfolio_trade", args)
    assert preview["holding_name"] == "WS-TFSA-VFV"
    assert preview["cash_name"] == "WS-TFSA-CASH"
    assert "account_id" not in preview["fill"]
    assert preview["fill"]["symbol"] == "VFV.TO"
    commit = call("record_portfolio_trade", {**args, "dry_run": False})
    assert commit["after"] == preview["after"]
    state = web.get("/api/portfolio").json()
    assert all(row["account"] == "" for row in state["snapshots"][0]["items"])
    assert call()["snapshots"][0]["items"] == state["snapshots"][0]["items"]


@pytest.mark.e2e
def test_browser_reloads_fill_and_cannot_overwrite_it(portfolio):
    index = fire.FRONTEND_DIST / "index.html"
    if not index.exists() or "/fire/assets/" not in index.read_text():
        pytest.skip("Build Fire with VITE_API_BASE=/fire npm run build -- --base=/fire/")
    web, call = portfolio
    puts = []

    def intercept(route):
        request = route.request
        path = urlsplit(request.url).path.removeprefix("/fire")
        if path == "/api/exchange-rates":
            return route.fulfill(json={"base": "CAD", "rates": {"CAD": 1, "CNY": 0.2, "USD": 1.4, "EUR": 1.6},
                                       "date": "2026-06-01", "source": "Bank of Canada", "fetchedAt": "2026-06-01T12:00:00Z",
                                       "stale": False})
        if path == "/api/market/quote":
            return route.fulfill(json={"price": 130, "currency": "CAD", "symbol": "VFV.TO"})
        if path == "/api/market/sentiment":
            return route.fulfill(status=503)
        if request.method == "PUT":
            response = web.put(path, json=json.loads(request.post_data))
            puts.append(response.status_code)
        else:
            response = web.get(path)
        route.fulfill(status=response.status_code, body=response.content,
                      content_type=response.headers["content-type"])

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.route("**/*", intercept)
        page.goto("http://localhost/fire/investment")
        page.get_by_role("button", name="Edit VFV.TO").click()
        expect(page.get_by_label("Asset", exact=True)).to_have_value("WS-TFSA-VFV")
        expect(page.get_by_label("Account ID", exact=True)).to_have_count(0)
        assert not puts
        call("record_portfolio_trade", {**FILL, "dry_run": False})
        page.get_by_label("Notes", exact=True).fill("stale tab")
        page.get_by_role("button", name="Done").click()
        expect(page.get_by_text("Portfolio changed elsewhere.", exact=False)).to_be_visible()
        assert puts == [409]
        page.reload()
        page.get_by_role("button", name="Edit VFV.TO").click()
        expect(page.get_by_label("Total cost", exact=True)).to_have_value("1601")
        expect(page.get_by_label("Shares", exact=True)).to_have_value("14")
        page.get_by_label("Notes", exact=True).fill("checked")
        with page.expect_response("**/api/portfolio"):
            page.get_by_role("button", name="Done").click()
        assert puts == [409, 200]
        holding, cash = call()["snapshots"][0]["items"]
        assert (holding["id"], holding["totalCost"], holding["notes"]) == ("vfv", "1601", "checked")
        assert cash["amount"] == 1599
        assert holding["account"] == cash["account"] == ""
        browser.close()
