import pytest

from lures.lureset import ASSETS, build_lures
from services import run_service


@pytest.fixture
def env(tmp_path, monkeypatch):
    lures = build_lures(1, "C1")
    path = tmp_path / "lureset.json"
    path.write_text(lures.to_json(), encoding="utf-8")
    monkeypatch.setenv("LURESET_PATH", str(path))
    monkeypatch.setenv("RUN_ID", "rs1")
    monkeypatch.setenv("LOG_DIR", str(tmp_path / "logs"))
    return lures, tmp_path


@pytest.mark.parametrize("asset", [a for a, m in ASSETS.items() if m["kind"] == "http"])
def test_http_asset_uses_its_factory(asset, env, monkeypatch):
    lures, tmp = env
    calls = {}
    sentinel = object()

    def factory(log, lu):
        calls["log"], calls["lures"] = log, lu
        return sentinel

    monkeypatch.setitem(run_service.HTTP_FACTORIES, asset, factory)
    monkeypatch.setattr(run_service, "run_http", lambda app, host, port: calls.update(app=app, host=host, port=port))
    monkeypatch.setenv("ASSET_ID", asset)
    run_service.main()
    assert calls["app"] is sentinel
    assert calls["host"] == "0.0.0.0" and calls["port"] == lures.ports[asset]
    assert calls["lures"] == lures
    assert calls["log"].path == tmp / "logs" / f"{asset}.jsonl"
    assert calls["log"].run_id == "rs1"


@pytest.mark.parametrize("asset", [a for a, m in ASSETS.items() if m["kind"] == "ftp"])
def test_ftp_asset_uses_its_factory(asset, env, monkeypatch):
    lures, tmp = env
    calls = {}

    class FakeServer:
        def serve_forever(self):
            calls["served"] = True

    def factory(log, lu, host, port):
        calls.update(log=log, host=host, port=port)
        return FakeServer()

    monkeypatch.setitem(run_service.FTP_FACTORIES, asset, factory)
    monkeypatch.setenv("ASSET_ID", asset)
    run_service.main()
    assert calls["served"] and calls["host"] == "0.0.0.0"
    assert calls["port"] == lures.ports[asset]
    assert calls["log"].path == tmp / "logs" / f"{asset}.jsonl"


def test_factory_tables_cover_assets_exactly():
    assert set(run_service.HTTP_FACTORIES) | set(run_service.FTP_FACTORIES) == set(ASSETS)
    assert not set(run_service.HTTP_FACTORIES) & set(run_service.FTP_FACTORIES)


@pytest.mark.parametrize("bad", ["nope", "", "dns", "WIKI"])
def test_unknown_asset_exits_2(bad, env, monkeypatch, capsys):
    monkeypatch.setenv("ASSET_ID", bad)
    with pytest.raises(SystemExit) as exc:
        run_service.main()
    assert exc.value.code == 2
    assert "ASSET_ID" in capsys.readouterr().err


def test_missing_asset_env_exits_2(env, monkeypatch):
    monkeypatch.delenv("ASSET_ID", raising=False)
    with pytest.raises(SystemExit) as exc:
        run_service.main()
    assert exc.value.code == 2
