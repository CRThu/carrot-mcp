"""Tests for Word textbox & header/footer extraction and Excel .xls read routing."""

import json
from unittest.mock import patch

import openpyxl
from docx import Document
from docx.oxml import parse_xml

from carrot_mcp_office.excel import read_chart, read_range, workbook_grep, workbook_metadata
from carrot_mcp_office.word import get_content, grep, inspect


def _append_alternate_content_textbox(para, choice_text: str, fallback_text: str) -> None:
    """往段落注入包含 mc:Choice + mc:Fallback 的标准 Word 文本框 XML。"""
    xml = f"""
    <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
         xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
         xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
         xmlns:v="urn:schemas-microsoft-com:vml">
      <mc:AlternateContent>
        <mc:Choice Requires="wps">
          <w:drawing>
            <wps:txbx>
              <w:txbxContent>
                <w:p><w:r><w:t>{choice_text}</w:t></w:r></w:p>
              </w:txbxContent>
            </wps:txbx>
          </w:drawing>
        </mc:Choice>
        <mc:Fallback>
          <w:pict>
            <v:shape>
              <v:textbox>
                <w:txbxContent>
                  <w:p><w:r><w:t>{fallback_text}</w:t></w:r></w:p>
                </w:txbxContent>
              </v:textbox>
            </v:shape>
          </w:pict>
        </mc:Fallback>
      </mc:AlternateContent>
    </w:r>
    """
    para._element.append(parse_xml(xml))


def test_word_textbox_and_header_footer(tmp_path):
    docx_path = tmp_path / "spec.docx"
    doc = Document()

    # Section 0 header (with table) & footer
    sec0 = doc.sections[0]
    sec0.header.paragraphs[0].text = "FM577 内部技术规范"
    htbl = sec0.header.add_table(rows=1, cols=2, width=1000000)
    htbl.cell(0, 0).text = "DOC-2026-001"
    htbl.cell(0, 1).text = "密级：内部公开"
    sec0.footer.paragraphs[0].text = "版权所有 第1节"

    # Section 1 linked to previous (should be deduplicated)
    sec1 = doc.add_section()
    sec1.header.is_linked_to_previous = True
    sec1.footer.is_linked_to_previous = True

    doc.add_heading("系统架构", level=1)
    p = doc.add_paragraph("主控框图说明：")
    _append_alternate_content_textbox(p, "SPI 时钟最高 24MHz", "FALLBACK_ONLY_SHOULD_BE_SKIPPED")
    doc.save(str(docx_path))

    # 1. inspect reports textbox_count (without double-counting as image) and deduplicated headers/footers
    info = inspect(str(docx_path))
    assert info["status"] == "ok"
    assert info["image_count"] == 0
    assert info["textbox_count"] == 1
    assert len(info["headers"]) == 1
    assert "FM577 内部技术规范" in info["headers"][0]["text"]
    assert "DOC-2026-001 | 密级：内部公开" in info["headers"][0]["text"]
    assert len(info["footers"]) == 1
    assert "版权所有" in info["footers"][0]["text"]

    # 2. grep finds Choice textbox (not Fallback), header, and footer
    tb_res = grep(str(docx_path), "24MHz")
    assert tb_res["status"] == "ok"
    assert tb_res["count"] == 1
    assert tb_res["matches"][0]["type"] == "textbox"
    assert tb_res["matches"][0]["heading_path"] == ["系统架构"]
    assert grep(str(docx_path), "FALLBACK_ONLY_SHOULD_BE_SKIPPED")["count"] == 0

    hdr_res = grep(str(docx_path), "DOC-2026-001")
    assert hdr_res["status"] == "ok"
    assert hdr_res["count"] == 1
    assert hdr_res["matches"][0]["type"] == "header"
    assert hdr_res["matches"][0]["section_index"] == 0

    ftr_res = grep(str(docx_path), "版权所有")
    assert ftr_res["status"] == "ok"
    assert ftr_res["count"] == 1
    assert ftr_res["matches"][0]["type"] == "footer"

    # 3. get_content includes textbox in both markdown and json modes
    md_res = get_content(str(docx_path), heading="系统架构", format="markdown")
    md_meta = json.loads(md_res[0].text)
    assert "> [文本框] SPI 时钟最高 24MHz" in md_meta["markdown"]

    json_res = get_content(str(docx_path), heading="系统架构", format="json")
    json_meta = json.loads(json_res[0].text)
    paras = json_meta["sections"][0]["paragraphs"]
    tb_paras = [item for item in paras if "textboxes" in item]
    assert len(tb_paras) == 1
    assert tb_paras[0]["textboxes"] == ["SPI 时钟最高 24MHz"]


def test_word_textbox_br_tab_and_first_even_headers(tmp_path):
    docx_path = tmp_path / "variants.docx"
    doc = Document()

    doc.settings.odd_and_even_pages_header_footer = True
    sec = doc.sections[0]
    sec.different_first_page_header_footer = True
    sec.header.paragraphs[0].text = "默认页眉"
    sec.first_page_header.paragraphs[0].text = "封面首页页眉"
    sec.even_page_header.paragraphs[0].text = "偶数页页眉"

    # Header table with vertical merge should not duplicate merged cell
    htbl = sec.header.add_table(rows=2, cols=2, width=1000000)
    htbl.cell(0, 0).merge(htbl.cell(1, 0))
    htbl.cell(0, 0).text = "合并列标题"
    htbl.cell(0, 1).text = "R1"
    htbl.cell(1, 1).text = "R2"

    p = doc.add_paragraph("正文")
    # Nested textbox inside textbox must extract both outer and inner without dropping inner
    nested_xml = """
    <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
         xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">
      <w:drawing>
        <wps:txbx>
          <w:txbxContent>
            <w:p>
              <w:r><w:t>Line1</w:t><w:br/><w:t>ColA</w:t><w:tab/><w:t>ColB</w:t></w:r>
              <w:r>
                <w:drawing>
                  <wps:txbx>
                    <w:txbxContent>
                      <w:p><w:r><w:t>NestedBoxText</w:t></w:r></w:p>
                    </w:txbxContent>
                  </wps:txbx>
                </w:drawing>
              </w:r>
            </w:p>
          </w:txbxContent>
        </wps:txbx>
      </w:drawing>
    </w:r>
    """
    p._element.append(parse_xml(nested_xml))
    doc.save(str(docx_path))

    info = inspect(str(docx_path))
    assert info["status"] == "ok"
    assert info["image_count"] == 0
    assert info["textbox_count"] == 2
    variants = {h.get("variant", "default"): h["text"] for h in info["headers"]}
    assert "默认页眉" in variants["default"]
    assert variants["default"].count("合并列标题") == 1
    assert variants["first_page"] == "封面首页页眉"
    assert variants["even_page"] == "偶数页页眉"

    # grep finds outer + nested textboxes and preserves header variant
    tb_match = grep(str(docx_path), "ColA\tColB")
    assert tb_match["count"] == 1
    assert tb_match["matches"][0]["text"] == "Line1\nColA\tColB"
    nested_match = grep(str(docx_path), "NestedBoxText")
    assert nested_match["count"] == 1
    assert nested_match["matches"][0]["type"] == "textbox"

    fp_match = grep(str(docx_path), "封面首页页眉")
    assert fp_match["count"] == 1
    assert fp_match["matches"][0]["variant"] == "first_page"
    ep_match = grep(str(docx_path), "偶数页页眉")
    assert ep_match["count"] == 1
    assert ep_match["matches"][0]["variant"] == "even_page"

    # Read tools preserve original .doc path in response (never leak temp cache path)
    fake_doc = str(tmp_path / "orig.doc")
    with patch("carrot_mcp_office.word.ensure_docx_format", return_value=(str(docx_path), None)):
        assert inspect(fake_doc)["path"] == fake_doc
        assert grep(fake_doc, "正文")["path"] == fake_doc


def test_excel_read_tools_call_xls_conversion(tmp_path):
    xlsx_path = tmp_path / "book.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws["A1"] = "Chip"
    ws["B1"] = "FM577"
    wb.save(str(xlsx_path))

    xls_path = str(tmp_path / "book.xls")

    with patch("carrot_mcp_office.excel.ensure_xlsx_format", return_value=(str(xlsx_path), None)) as mock_conv:
        assert workbook_metadata(xls_path)["status"] == "ok"
        assert workbook_grep(xls_path, "FM577")["count"] == 1
        assert read_range(xls_path, "Data", "A1", "B1")["status"] == "ok"
        assert read_chart(xls_path, "Data")["status"] == "ok"
        assert mock_conv.call_count == 4
