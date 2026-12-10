import datetime as dt

from e3_mcp.config import load_whitelist
from e3_mcp.e3_client import quality_ok, to_jsonable
from e3_mcp.project_index import _like, script_blocks, tag_candidates, utf16_strings


def test_whitelist_ignores_comments_and_case(tmp_path):
    f = tmp_path / "wl.txt"
    f.write_text("# comentário\n\nCAG_DADOS.Teste.Value  # liberado\n", encoding="utf-8")
    assert load_whitelist(f) == {"cag_dados.teste.value"}
    assert load_whitelist(tmp_path / "nao_existe.txt") == set()


def test_quality():
    assert quality_ok(192) and quality_ok(216)
    assert not quality_ok(0) and not quality_ok(20) and not quality_ok(None)


def test_to_jsonable():
    assert to_jsonable(dt.datetime(1899, 12, 30)) is None
    assert to_jsonable(dt.datetime(2026, 11, 30, 10, 0)) == "2026-11-30T10:00:00.000"
    assert to_jsonable((1, 2.5, "a")) == [1, 2.5, "a"]
    assert to_jsonable(float("nan")) == "nan"


def test_utf16_strings():
    data = b"\x01\x02" + "Dados.Tag1.Value".encode("utf-16-le") + b"\x00\x00\xff" + "ab".encode("utf-16-le")
    assert utf16_strings(data) == ["Dados.Tag1.Value"]


def test_tag_candidates():
    text = ('Set o = Application.GetObject(":CAG_DADOS.PAINEIS.[PR-CAG01]")\r\n'
            'x = ELETRICA_DADOS.DADOS_UNIFILARES.UpsX1.EletricOut1.Value + Screen.Item("a").Value\r\n'
            'img = "fundo.png"')
    found = tag_candidates(text)
    assert ":CAG_DADOS.PAINEIS.[PR-CAG01]" in found
    assert "ELETRICA_DADOS.DADOS_UNIFILARES.UpsX1.EletricOut1.Value" in found
    assert not any(t.startswith("Application") or t.startswith("Screen") for t in found)


def test_script_blocks():
    code = "Sub Botao_Click()\r\n\tMsgBox 1\r\nEnd Sub\r\nFunction F(x)\r\nF = x\r\nEnd Function"
    names = [n for n, _ in script_blocks(code)]
    assert names == ["Botao_Click", "F"]


def test_like():
    assert _like("UpsX1") == "%UpsX1%"
    assert _like("CAG_*") == "CAG\\_%"
    assert _like("50%") == "%50\\%%"
