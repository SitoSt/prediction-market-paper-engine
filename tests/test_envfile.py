from prediction_engine.envfile import load_env_file


def test_loads_new_names_and_never_overrides_the_real_environment(tmp_path):
    path = tmp_path / ".env"
    path.write_text("# comment\n\nJUPITER_API_KEY=abc123\nexport OTHER='quoted value'\nEMPTY=\nKEPT=from-file\n")
    environ = {"KEPT": "from-environment"}
    assert load_env_file(path, environ) == ["JUPITER_API_KEY", "OTHER"]
    assert environ == {"KEPT": "from-environment", "JUPITER_API_KEY": "abc123", "OTHER": "quoted value"}


def test_a_missing_file_is_fine(tmp_path):
    assert load_env_file(tmp_path / "nope.env", {}) == []


def test_a_utf8_bom_does_not_hide_the_first_key(tmp_path):
    path = tmp_path / ".env"
    path.write_bytes("\ufeffJUPITER_API_KEY=abc123\nOTHER=2\n".encode())
    environ = {}
    assert load_env_file(path, environ) == ["JUPITER_API_KEY", "OTHER"]
    assert environ["JUPITER_API_KEY"] == "abc123"
