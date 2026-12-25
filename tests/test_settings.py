from config.settings import get_settings


def test_token_comes_from_the_shared_env_and_reloads(tmp_path, monkeypatch):
    for name in ("KITE_API_KEY", "KITE_ACCESS_TOKEN", "DISCORD_WEBHOOK_URL", "NSE_ENV_PATH"):
        monkeypatch.delenv(name, raising=False)
    shared = tmp_path / "shared.env"
    shared.write_text("KITE_API_KEY=key\nKITE_ACCESS_TOKEN='old'\n")
    # A leftover setting of the old gold engine must not break loading
    (tmp_path / ".env").write_text(f"NSE_ENV_PATH={shared}\nDISCORD_WEBHOOK_URL=https://example.test/hook\nLIVE_ORDER_PLACEMENT=true\n")
    monkeypatch.chdir(tmp_path)
    s = get_settings()
    assert (s.kite_api_key, s.kite_access_token) == ("key", "old")
    shared.write_text("KITE_API_KEY=key\nKITE_ACCESS_TOKEN=new\n")
    assert s.reload_credentials() == "new"
