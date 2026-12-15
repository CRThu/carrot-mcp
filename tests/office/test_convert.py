"""Tests for legacy Office format conversion (convert.py)."""

import os
import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest

from carrot_mcp_office.convert import (
    CONVERT_TIMEOUT_SECONDS,
    _cli_main,
    _converted_cache_path,
    _copy_file_shared,
    _has_win32com,
    _convert_doc_to_docx,
    _convert_doc_to_docx_inproc,
    _convert_xls_to_xlsx,
    _convert_xls_to_xlsx_inproc,
    _run_com_subprocess,
    convert_legacy_file,
    ensure_docx_format,
    ensure_xlsx_format,
    format_lock_error,
    readable_file_path,
    reject_legacy_write,
)
from carrot_mcp_office.excel import (
    copy_range,
    create_sheet,
    delete_columns,
    delete_range,
    delete_rows,
    delete_sheet,
    format_range,
    insert_columns,
    insert_rows,
    rename_sheet,
    write_chart,
    write_range,
)
from carrot_mcp_office.server import convert_legacy
from carrot_mcp_office.word import (
    delete_image,
    delete_para,
    delete_table,
    format_para,
    format_table,
    insert_image,
    insert_para,
    insert_table,
    modify_para,
    modify_table,
)


# --- _has_win32com ---


def test_has_win32com():
    # Test when win32com is present / absent
    result = _has_win32com()
    assert isinstance(result, bool)


def test_has_win32com_import_error():
    with patch.dict(sys.modules, {"win32com.client": None}):
        with patch("builtins.__import__", side_effect=ImportError("No module named win32com")):
            assert _has_win32com() is False


# --- ensure_docx_format ---


def test_ensure_docx_not_doc():
    path, err = ensure_docx_format("test.docx")
    assert path == "test.docx"
    assert err is None


def test_ensure_docx_file_not_found(tmp_path):
    non_existent = str(tmp_path / "not_found.doc")
    path, err = ensure_docx_format(non_existent)
    assert path == non_existent
    assert err is None


def test_ensure_docx_reuse_existing(tmp_path, monkeypatch):
    monkeypatch.setattr("carrot_mcp_office.convert.tempfile.gettempdir", lambda: str(tmp_path / "sys_tmp"))
    doc_file = tmp_path / "test.doc"
    doc_file.write_text("dummy")
    os.utime(str(doc_file), (1000, 1000))
    cached_docx = _converted_cache_path(str(doc_file), ".docx")
    assert "carrot-mcp-office" in cached_docx
    os.makedirs(os.path.dirname(cached_docx), exist_ok=True)
    with open(cached_docx, "w") as f:
        f.write("dummy docx")

    path, err = ensure_docx_format(str(doc_file))
    assert path == cached_docx
    assert err is None
    # Source directory must NOT be polluted
    assert not (tmp_path / "test.docx").exists()


def test_ensure_docx_reconvert_if_doc_newer(tmp_path, monkeypatch):
    monkeypatch.setattr("carrot_mcp_office.convert.tempfile.gettempdir", lambda: str(tmp_path / "sys_tmp"))
    doc_file = tmp_path / "test.doc"
    doc_file.write_text("dummy doc v1")
    os.utime(str(doc_file), (2000, 2000))
    old_cached = _converted_cache_path(str(doc_file), ".docx")
    os.makedirs(os.path.dirname(old_cached), exist_ok=True)
    with open(old_cached, "w") as f:
        f.write("old docx")

    # Replace source with an OLDER mtime and different size -> fingerprint changes, must reconvert
    doc_file.write_text("dummy doc v2 longer")
    os.utime(str(doc_file), (1000, 1000))
    new_cached = _converted_cache_path(str(doc_file), ".docx")
    assert new_cached != old_cached

    with patch("carrot_mcp_office.convert._has_win32com", return_value=True):
        with patch("carrot_mcp_office.convert._convert_doc_to_docx", return_value=new_cached) as mock_conv:
            path, err = ensure_docx_format(str(doc_file))
            assert path == new_cached
            assert err is None
            mock_conv.assert_called_once_with(str(doc_file), output_path=new_cached)


def test_ensure_docx_no_win32com(tmp_path):
    doc_file = tmp_path / "test.doc"
    doc_file.write_text("dummy")

    with patch("carrot_mcp_office.convert._has_win32com", return_value=False):
        path, err = ensure_docx_format(str(doc_file))
        assert path == str(doc_file)
        assert "requires pywin32" in err


def test_ensure_docx_conversion_failure(tmp_path):
    doc_file = tmp_path / "test.doc"
    doc_file.write_text("dummy")

    with patch("carrot_mcp_office.convert._has_win32com", return_value=True):
        with patch("carrot_mcp_office.convert._convert_doc_to_docx", side_effect=Exception("Word error")):
            path, err = ensure_docx_format(str(doc_file))
            assert path == str(doc_file)
            assert "Failed to convert .doc to .docx: Word error" in err


# --- ensure_xlsx_format ---


def test_ensure_xlsx_not_xls():
    path, err = ensure_xlsx_format("test.xlsx")
    assert path == "test.xlsx"
    assert err is None


def test_ensure_xlsx_file_not_found(tmp_path):
    non_existent = str(tmp_path / "not_found.xls")
    path, err = ensure_xlsx_format(non_existent)
    assert path == non_existent
    assert err is None


def test_ensure_xlsx_reuse_existing(tmp_path, monkeypatch):
    monkeypatch.setattr("carrot_mcp_office.convert.tempfile.gettempdir", lambda: str(tmp_path / "sys_tmp"))
    xls_file = tmp_path / "test.xls"
    xls_file.write_text("dummy")
    os.utime(str(xls_file), (1000, 1000))
    cached_xlsx = _converted_cache_path(str(xls_file), ".xlsx")
    assert "carrot-mcp-office" in cached_xlsx
    os.makedirs(os.path.dirname(cached_xlsx), exist_ok=True)
    with open(cached_xlsx, "w") as f:
        f.write("dummy xlsx")

    path, err = ensure_xlsx_format(str(xls_file))
    assert path == cached_xlsx
    assert err is None
    assert not (tmp_path / "test.xlsx").exists()


def test_ensure_xlsx_reconvert_if_xls_newer(tmp_path, monkeypatch):
    monkeypatch.setattr("carrot_mcp_office.convert.tempfile.gettempdir", lambda: str(tmp_path / "sys_tmp"))
    xls_file = tmp_path / "test.xls"
    xls_file.write_text("dummy xls v1")
    os.utime(str(xls_file), (2000, 2000))
    old_cached = _converted_cache_path(str(xls_file), ".xlsx")
    os.makedirs(os.path.dirname(old_cached), exist_ok=True)
    with open(old_cached, "w") as f:
        f.write("old xlsx")

    # Replace source with an OLDER mtime and different size -> fingerprint changes, must reconvert
    xls_file.write_text("dummy xls v2 longer")
    os.utime(str(xls_file), (1000, 1000))
    new_cached = _converted_cache_path(str(xls_file), ".xlsx")
    assert new_cached != old_cached

    with patch("carrot_mcp_office.convert._has_win32com", return_value=True):
        with patch("carrot_mcp_office.convert._convert_xls_to_xlsx", return_value=new_cached) as mock_conv:
            path, err = ensure_xlsx_format(str(xls_file))
            assert path == new_cached
            assert err is None
            mock_conv.assert_called_once_with(str(xls_file), output_path=new_cached)


def test_ensure_xlsx_no_win32com(tmp_path):
    xls_file = tmp_path / "test.xls"
    xls_file.write_text("dummy")

    with patch("carrot_mcp_office.convert._has_win32com", return_value=False):
        path, err = ensure_xlsx_format(str(xls_file))
        assert path == str(xls_file)
        assert "requires pywin32" in err


def test_ensure_xlsx_conversion_failure(tmp_path):
    xls_file = tmp_path / "test.xls"
    xls_file.write_text("dummy")

    with patch("carrot_mcp_office.convert._has_win32com", return_value=True):
        with patch("carrot_mcp_office.convert._convert_xls_to_xlsx", side_effect=Exception("Excel error")):
            path, err = ensure_xlsx_format(str(xls_file))
            assert path == str(xls_file)
            assert "Failed to convert .xls to .xlsx: Excel error" in err


# --- _convert_doc_to_docx_inproc and _convert_xls_to_xlsx_inproc implementation tests ---


def test_convert_doc_to_docx_mock(tmp_path):
    doc_file = tmp_path / "sample.doc"
    doc_file.write_text("dummy")
    out_file = tmp_path / "sample.docx"

    mock_word = MagicMock()
    mock_doc = MagicMock()
    mock_word.Documents.Open.return_value = mock_doc

    mock_win32com = MagicMock()
    mock_win32com.client.DispatchEx.return_value = mock_word
    mock_pythoncom = MagicMock()

    with patch.dict(sys.modules, {"win32com": mock_win32com, "win32com.client": mock_win32com.client, "pythoncom": mock_pythoncom}):
        _convert_doc_to_docx_inproc(str(doc_file), str(out_file))
        mock_pythoncom.CoInitialize.assert_called_once()
        mock_win32com.client.DispatchEx.assert_called_once_with("Word.Application")
        assert mock_word.Visible is False
        assert mock_word.DisplayAlerts == 0
        assert mock_word.AutomationSecurity == 3
        mock_word.Documents.Open.assert_called_once_with(
            os.path.abspath(str(doc_file)),
            ConfirmConversions=False,
            ReadOnly=True,
            AddToRecentFiles=False,
            PasswordDocument="",
            WritePasswordDocument="",
            NoEncodingDialog=True,
        )
        mock_doc.SaveAs.assert_called_once_with(os.path.abspath(str(out_file)), FileFormat=16)
        mock_doc.Close.assert_called_once_with(SaveChanges=0)
        mock_word.Quit.assert_called_once()
        mock_pythoncom.CoUninitialize.assert_called_once()


def test_convert_doc_to_docx_cleanup_on_error(tmp_path):
    doc_file = tmp_path / "sample.doc"
    doc_file.write_text("dummy")
    out_file = tmp_path / "sample.docx"

    mock_word = MagicMock()
    mock_doc = MagicMock()
    mock_word.Documents.Open.return_value = mock_doc
    mock_doc.SaveAs.side_effect = RuntimeError("SaveAs failed")

    mock_win32com = MagicMock()
    mock_win32com.client.DispatchEx.return_value = mock_word
    mock_pythoncom = MagicMock()

    with patch.dict(sys.modules, {"win32com": mock_win32com, "win32com.client": mock_win32com.client, "pythoncom": mock_pythoncom}):
        with pytest.raises(RuntimeError, match="SaveAs failed"):
            _convert_doc_to_docx_inproc(str(doc_file), str(out_file))

        mock_doc.Close.assert_called_once_with(SaveChanges=0)
        mock_word.Quit.assert_called_once()
        mock_pythoncom.CoUninitialize.assert_called_once()


def test_convert_xls_to_xlsx_mock(tmp_path):
    xls_file = tmp_path / "sample.xls"
    xls_file.write_text("dummy")
    out_file = tmp_path / "sample.xlsx"

    mock_excel = MagicMock()
    mock_wb = MagicMock()
    mock_excel.Workbooks.Open.return_value = mock_wb

    mock_win32com = MagicMock()
    mock_win32com.client.DispatchEx.return_value = mock_excel
    mock_pythoncom = MagicMock()

    with patch.dict(sys.modules, {"win32com": mock_win32com, "win32com.client": mock_win32com.client, "pythoncom": mock_pythoncom}):
        _convert_xls_to_xlsx_inproc(str(xls_file), str(out_file))
        mock_pythoncom.CoInitialize.assert_called_once()
        mock_win32com.client.DispatchEx.assert_called_once_with("Excel.Application")
        assert mock_excel.Visible is False
        assert mock_excel.DisplayAlerts is False
        assert mock_excel.AutomationSecurity == 3
        mock_excel.Workbooks.Open.assert_called_once_with(
            os.path.abspath(str(xls_file)),
            UpdateLinks=0,
            ReadOnly=True,
            Password="",
            WriteResPassword="",
            IgnoreReadOnlyRecommended=True,
            Notify=False,
        )
        mock_wb.SaveAs.assert_called_once_with(os.path.abspath(str(out_file)), FileFormat=51)
        mock_wb.Close.assert_called_once_with(SaveChanges=False)
        mock_excel.Quit.assert_called_once()
        mock_pythoncom.CoUninitialize.assert_called_once()


def test_convert_xls_to_xlsx_cleanup_on_error(tmp_path):
    xls_file = tmp_path / "sample.xls"
    xls_file.write_text("dummy")
    out_file = tmp_path / "sample.xlsx"

    mock_excel = MagicMock()
    mock_wb = MagicMock()
    mock_excel.Workbooks.Open.return_value = mock_wb
    mock_wb.SaveAs.side_effect = RuntimeError("SaveAs failed")

    mock_win32com = MagicMock()
    mock_win32com.client.DispatchEx.return_value = mock_excel
    mock_pythoncom = MagicMock()

    with patch.dict(sys.modules, {"win32com": mock_win32com, "win32com.client": mock_win32com.client, "pythoncom": mock_pythoncom}):
        with pytest.raises(RuntimeError, match="SaveAs failed"):
            _convert_xls_to_xlsx_inproc(str(xls_file), str(out_file))

        mock_wb.Close.assert_called_once_with(SaveChanges=False)
        mock_excel.Quit.assert_called_once()
        mock_pythoncom.CoUninitialize.assert_called_once()


def test_convert_subprocess_timeout(tmp_path):
    with patch("carrot_mcp_office.convert.subprocess.run", side_effect=subprocess.TimeoutExpired("cmd", 120)):
        with pytest.raises(TimeoutError, match="timed out after 120s"):
            _run_com_subprocess("doc", str(tmp_path / "a.doc"), str(tmp_path / "a.docx"))


def test_convert_doc_via_temp_atomic_replace(tmp_path, monkeypatch):
    sys_tmp = tmp_path / "sys_tmp"
    sys_tmp.mkdir()
    monkeypatch.setattr("carrot_mcp_office.convert.tempfile.gettempdir", lambda: str(sys_tmp))
    doc_file = tmp_path / "report.doc"
    doc_file.write_bytes(b"legacy-doc-bytes")
    explicit_out = tmp_path / "out_dir" / "report_modern.docx"

    def fake_subproc(kind, src, dst, timeout=CONVERT_TIMEOUT_SECONDS):
        assert kind == "doc"
        # COM receives a temp copy, never the original file path
        assert os.path.abspath(src) != os.path.abspath(str(doc_file))
        assert timeout == 120
        with open(dst, "wb") as f:
            f.write(b"converted-docx")

    with patch("carrot_mcp_office.convert._run_com_subprocess", side_effect=fake_subproc):
        out = _convert_doc_to_docx(str(doc_file), output_path=str(explicit_out))
        assert out == os.path.abspath(str(explicit_out))
        assert explicit_out.read_bytes() == b"converted-docx"
        # Source directory has no sibling .docx
        assert not (tmp_path / "report.docx").exists()


def test_convert_legacy_tool_and_validation(tmp_path):
    doc_file = tmp_path / "old.doc"
    doc_file.write_bytes(b"legacy")
    out_docx = tmp_path / "custom" / "new.docx"

    with patch("carrot_mcp_office.convert._has_win32com", return_value=True):
        with patch("carrot_mcp_office.convert._convert_doc_to_docx", return_value=str(out_docx)) as mock_conv:
            res = convert_legacy(str(doc_file), str(out_docx))
            assert res["status"] == "ok"
            assert res["source_path"] == str(doc_file)
            assert res["output_path"] == str(out_docx)
            mock_conv.assert_called_once_with(str(doc_file), output_path=str(out_docx))

    # Wrong output extension rejected
    bad_ext = convert_legacy(str(doc_file), str(tmp_path / "new.xlsx"))
    assert bad_ext["status"] == "error"
    assert ".docx" in bad_ext["message"]

    # Unsupported source extension rejected
    docx_src = tmp_path / "already.docx"
    docx_src.write_bytes(b"modern")
    bad_src = convert_legacy(str(docx_src), str(tmp_path / "out.docx"))
    assert bad_src["status"] == "error"
    assert "Unsupported legacy format" in bad_src["message"]

    # Missing source rejected
    missing = convert_legacy(str(tmp_path / "missing.doc"), str(out_docx))
    assert missing["status"] == "error"
    assert "not found" in missing["message"].lower()

    # .xls -> .xlsx success
    xls_file = tmp_path / "old.xls"
    xls_file.write_bytes(b"legacy-xls")
    out_xlsx = tmp_path / "custom" / "new.xlsx"
    with patch("carrot_mcp_office.convert._has_win32com", return_value=True):
        with patch("carrot_mcp_office.convert._convert_xls_to_xlsx", return_value=str(out_xlsx)) as mock_xls:
            res_xls = convert_legacy(str(xls_file), str(out_xlsx))
            assert res_xls["status"] == "ok"
            assert res_xls["output_path"] == str(out_xlsx)
            mock_xls.assert_called_once_with(str(xls_file), output_path=str(out_xlsx))

    # os.replace PermissionError attributes output_path (never leaks .tmp_* staging path)
    def fake_subproc_ok(kind, src, dst, timeout=CONVERT_TIMEOUT_SECONDS):
        with open(dst, "wb") as f:
            f.write(b"converted")

    with patch("carrot_mcp_office.convert._has_win32com", return_value=True):
        with patch("carrot_mcp_office.convert._run_com_subprocess", side_effect=fake_subproc_ok):
            with patch("carrot_mcp_office.convert.os.replace", side_effect=PermissionError(13, "denied", "staged.tmp", None, str(out_docx))):
                locked_out = convert_legacy(str(doc_file), str(out_docx))
                assert locked_out["status"] == "error"
                assert str(out_docx) in locked_out["message"]
                assert ".tmp_" not in locked_out["message"]


def test_write_tools_reject_legacy_formats(tmp_path):
    doc_path = str(tmp_path / "legacy.doc")
    xls_path = str(tmp_path / "legacy.xls")

    assert reject_legacy_write(str(tmp_path / "ok.docx")) is None
    assert reject_legacy_write(str(tmp_path / "ok.xlsx")) is None

    for res in (
        insert_para(doc_path, "hello"),
        modify_para(doc_path, 0, "hello"),
        format_para(doc_path, 0, bold=True),
        delete_para(doc_path, 0),
        insert_table(doc_path, 1, 1),
        modify_table(doc_path, 0, 0, 0, "cell"),
        format_table(doc_path, 0),
        delete_table(doc_path, 0),
        insert_image(doc_path, "img.png"),
        delete_image(doc_path, 0),
        create_sheet(xls_path, "S1"),
        rename_sheet(xls_path, "S1", "S2"),
        delete_sheet(xls_path, "S1"),
        insert_rows(xls_path, "S1", 1),
        delete_rows(xls_path, "S1", 1),
        insert_columns(xls_path, "S1", 1),
        delete_columns(xls_path, "S1", 1),
        write_range(xls_path, "S1", "A1", [["x"]]),
        copy_range(xls_path, "S1", "A1", "A1", "B1"),
        delete_range(xls_path, "S1", "A1", "A1"),
        write_chart(xls_path, "S1", "bar", "A1:B2", "D1"),
        format_range(xls_path, "S1", "A1", "A1", bold=True),
    ):
        assert res["status"] == "error"
        assert "convert_legacy" in res["message"]


def test_readable_file_path_propagates_inner_permission_error(tmp_path):
    src = tmp_path / "normal.docx"
    src.write_bytes(b"payload")

    # PermissionError raised INSIDE caller's with-block must propagate, not double-yield
    with pytest.raises(PermissionError, match="inner lock"):
        with readable_file_path(str(src)) as rp:
            assert rp == str(src)
            raise PermissionError("inner lock")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ctypes shared-read test")
def test_copy_file_shared_windows_ctypes_fallback(tmp_path):
    src = tmp_path / "locked_src.bin"
    dst = tmp_path / "copied_dst.bin"
    src.write_bytes(b"hello-shared-world")

    with patch("carrot_mcp_office.convert.shutil.copy2", side_effect=PermissionError("locked")):
        _copy_file_shared(str(src), str(dst))
    assert dst.read_bytes() == b"hello-shared-world"

    # Non-existent file under ctypes fallback must raise PermissionError via INVALID_HANDLE_VALUE
    with patch("carrot_mcp_office.convert.shutil.copy2", side_effect=PermissionError("locked")):
        with pytest.raises(PermissionError, match="Cannot read locked file"):
            _copy_file_shared(str(tmp_path / "does_not_exist.bin"), str(tmp_path / "out.bin"))


def test_cli_main_dispatch():
    assert _cli_main(["convert.py"]) == 2
    assert _cli_main(["convert.py", "ppt", "a", "b"]) == 2

    with patch("carrot_mcp_office.convert._convert_doc_to_docx_inproc") as mock_doc:
        assert _cli_main(["convert.py", "doc", "a.doc", "a.docx"]) == 0
        mock_doc.assert_called_once_with("a.doc", "a.docx")

    with patch("carrot_mcp_office.convert._convert_xls_to_xlsx_inproc", side_effect=RuntimeError("boom")):
        assert _cli_main(["convert.py", "xls", "a.xls", "a.xlsx"]) == 1


def test_readable_file_path_fallback_on_permission_error(tmp_path):
    src = tmp_path / "locked.docx"
    src.write_bytes(b"payload")
    real_open = open

    def fake_copy(s, d):
        with real_open(d, "wb") as f:
            f.write(b"payload")

    with patch("builtins.open", side_effect=PermissionError("locked")):
        with patch("carrot_mcp_office.convert._copy_file_shared", side_effect=fake_copy) as mock_copy:
            with readable_file_path(str(src)) as rp:
                assert rp != str(src)
                assert rp.endswith(".docx")
                mock_copy.assert_called_once()
            assert not os.path.exists(rp)


def test_format_lock_error():
    msg = format_lock_error("C:/a.docx", PermissionError("denied"))
    assert "locked by another application" in msg
    assert "C:/a.docx" in msg
