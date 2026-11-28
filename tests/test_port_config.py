import pytest

import main


def test_configured_port_defaults_to_8000_when_file_missing(tmp_path):
    assert main._get_configured_port(path=str(tmp_path / "port.txt")) == 8000


def test_configured_port_reads_valid_value(tmp_path):
    p = tmp_path / "port.txt"
    p.write_text("  8001\n", encoding="utf-8")
    assert main._get_configured_port(path=str(p)) == 8001


@pytest.mark.parametrize("raw", ["", "   ", "abc", "80.5", "0", "-1", "99999", "70000"])
def test_configured_port_rejects_bad_values(tmp_path, raw):
    p = tmp_path / "port.txt"
    p.write_text(raw, encoding="utf-8")
    assert main._get_configured_port(path=str(p)) == 8000


def test_port_constant_is_a_sane_port_number():
    assert isinstance(main.PORT, int)
    assert 1 <= main.PORT <= 65535
