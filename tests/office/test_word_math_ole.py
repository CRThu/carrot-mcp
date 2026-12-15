"""Tests for Word OMML formula conversion, VML/OLE (Visio/MathType) extraction, and EMF/WMF rasterization."""

from __future__ import annotations

import base64
import ctypes
import json
import sys
from ctypes import wintypes
from unittest.mock import patch

import pytest
from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import parse_xml

from carrot_mcp_office._metafile import _compute_target_size, is_metafile, metafile_to_png
from carrot_mcp_office._omml import omml_to_latex
from carrot_mcp_office.word import get_content, get_outline, get_table, grep, inspect

# 最小合法 1x1 白色 PNG 字节流
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC"
)
_PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _add_image_part(doc: Document, name: str, blob: bytes, content_type: str) -> str:
    """往 docx package 写入一个图片 part 并建立文档关系，返回 rId。"""
    part = Part(PackURI(f"/word/media/{name}"), content_type, blob, doc.part.package)
    return doc.part.relate_to(part, RT.IMAGE)


def _create_minimal_emf_bytes() -> bytes:
    """使用 Windows GDI 原生 API 现场生成一份最小合法的 EMF 元文件字节流（零外部测试资源依赖）。"""
    gdi32 = ctypes.WinDLL("gdi32")

    class _RECT(ctypes.Structure):
        _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

    gdi32.CreateEnhMetaFileW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.POINTER(_RECT), wintypes.LPCWSTR]
    gdi32.CreateEnhMetaFileW.restype = wintypes.HDC
    gdi32.Rectangle.argtypes = [wintypes.HDC, wintypes.INT, wintypes.INT, wintypes.INT, wintypes.INT]
    gdi32.Rectangle.restype = wintypes.BOOL
    gdi32.CloseEnhMetaFile.argtypes = [wintypes.HDC]
    gdi32.CloseEnhMetaFile.restype = wintypes.HANDLE
    gdi32.GetEnhMetaFileBits.argtypes = [wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p]
    gdi32.GetEnhMetaFileBits.restype = wintypes.UINT
    gdi32.DeleteEnhMetaFile.argtypes = [wintypes.HANDLE]
    gdi32.DeleteEnhMetaFile.restype = wintypes.BOOL

    rect = _RECT(0, 0, 2000, 1000)  # 20mm x 10mm (0.01mm units)
    hdc = gdi32.CreateEnhMetaFileW(None, None, ctypes.byref(rect), None)
    assert hdc
    gdi32.Rectangle(hdc, 10, 10, 100, 50)
    hemf = gdi32.CloseEnhMetaFile(hdc)
    assert hemf
    try:
        size = gdi32.GetEnhMetaFileBits(hemf, 0, None)
        assert size > 0
        buf = ctypes.create_string_buffer(size)
        written = gdi32.GetEnhMetaFileBits(hemf, size, buf)
        assert written == size
        return buf.raw
    finally:
        gdi32.DeleteEnhMetaFile(hemf)


def test_omml_to_latex_structures():
    """验证常见 OMML 数学结构转换为标准 LaTeX。"""
    # 分式 + 根号 + 上下标: x = (-b ± √(b^2 - 4ac)) / (2a)
    quad_xml = """
    <m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
      <m:r><m:t>x=</m:t></m:r>
      <m:f>
        <m:num>
          <m:r><m:t>-b±</m:t></m:r>
          <m:rad>
            <m:e>
              <m:sSup><m:e><m:r><m:t>b</m:t></m:r></m:e><m:sup><m:r><m:t>2</m:t></m:r></m:sup></m:sSup>
              <m:r><m:t>-4ac</m:t></m:r>
            </m:e>
          </m:rad>
        </m:num>
        <m:den><m:r><m:t>2a</m:t></m:r></m:den>
      </m:f>
    </m:oMath>
    """
    latex = omml_to_latex(parse_xml(quad_xml))
    assert r"\frac{" in latex
    assert r"\pm" in latex
    assert r"\sqrt{b^{2}-4ac}" in latex
    assert "{2a}" in latex

    # 求和 + 矩阵 + 定界符
    sum_xml = """
    <m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
      <m:nary>
        <m:naryPr><m:chr m:val="∑"/></m:naryPr>
        <m:sub><m:r><m:t>i=1</m:t></m:r></m:sub>
        <m:sup><m:r><m:t>n</m:t></m:r></m:sup>
        <m:e><m:sSub><m:e><m:r><m:t>x</m:t></m:r></m:e><m:sub><m:r><m:t>i</m:t></m:r></m:sub></m:sSub></m:e>
      </m:nary>
    </m:oMath>
    """
    assert omml_to_latex(parse_xml(sum_xml)) == r"\sum_{i=1}^{n} x_{i}"

    matrix_xml = """
    <m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
      <m:d>
        <m:dPr><m:begChr m:val="["/><m:endChr m:val="]"/></m:dPr>
        <m:e>
          <m:m>
            <m:mr><m:e><m:r><m:t>1</m:t></m:r></m:e><m:e><m:r><m:t>0</m:t></m:r></m:e></m:mr>
            <m:mr><m:e><m:r><m:t>0</m:t></m:r></m:e><m:e><m:r><m:t>1</m:t></m:r></m:e></m:mr>
          </m:m>
        </m:e>
      </m:d>
    </m:oMath>
    """
    mat_latex = omml_to_latex(parse_xml(matrix_xml))
    assert r"\left[" in mat_latex
    assert r"\begin{matrix} 1 & 0 \\ 0 & 1 \end{matrix}" in mat_latex
    assert r"\right]" in mat_latex


def test_word_omml_in_paragraph_and_table(tmp_path):
    """验证正文段落与表格单元格内的 OMML 公式在 inspect/get_content/get_table/grep 中均可正常读取。"""
    docx_path = tmp_path / "omml.docx"
    doc = Document()
    doc.add_heading("时钟计算", level=1)

    p = doc.add_paragraph()
    p._element.append(
        parse_xml(
            """
            <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
              <w:t>采样频率满足 </w:t>
            </w:r>
            """
        )
    )
    p._element.append(
        parse_xml(
            """
            <m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
              <m:sSub><m:e><m:r><m:t>f</m:t></m:r></m:e><m:sub><m:r><m:t>s</m:t></m:r></m:sub></m:sSub>
              <m:r><m:t>=</m:t></m:r>
              <m:f><m:num><m:r><m:t>1</m:t></m:r></m:num><m:den><m:r><m:t>T</m:t></m:r></m:den></m:f>
            </m:oMath>
            """
        )
    )

    # 纯块级公式段落（确保 non_empty_paragraphs 计入）
    p_block = doc.add_paragraph()
    p_block._element.append(
        parse_xml(
            """
            <m:oMathPara xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
              <m:oMath>
                <m:r><m:t>E=mc</m:t></m:r>
              </m:oMath>
            </m:oMathPara>
            """
        )
    )

    # 表格单元格含 OMML
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "参数"
    tbl.cell(0, 1).text = "公式"
    tbl.cell(1, 0).text = "增益"
    tbl.cell(1, 1).paragraphs[0]._element.append(
        parse_xml(
            """
            <m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
              <m:f><m:num><m:r><m:t>Vout</m:t></m:r></m:num><m:den><m:r><m:t>Vin</m:t></m:r></m:den></m:f>
            </m:oMath>
            """
        )
    )
    doc.save(str(docx_path))

    info = inspect(str(docx_path))
    assert info["status"] == "ok"
    assert info["math_count"] == 3
    assert info["non_empty_paragraphs"] == 3  # heading + inline math para + block math para

    res = get_content(str(docx_path), heading="时钟计算", format="markdown")
    meta = json.loads(res[0].text)
    assert r"$f_{s}=\frac{1}{T}$" in meta["markdown"]
    assert "$$E=mc$$" in meta["markdown"]
    assert r"$\frac{Vout}{Vin}$" in meta["markdown"]

    t_res = get_table(str(docx_path), table_index=0, format="json")
    assert t_res["status"] == "ok"
    assert t_res["data"][1][1] == r"$\frac{Vout}{Vin}$"

    g_res = grep(str(docx_path), r"\frac{Vout}{Vin}")
    assert g_res["status"] == "ok"
    assert g_res["count"] == 1
    assert g_res["matches"][0]["type"] == "table"


def test_word_vml_ole_and_table_images(tmp_path):
    """验证 Visio OLE、MathType OLE、VML 图片、表格合并单元格去重及 mc:AlternateContent 去重。"""
    docx_path = tmp_path / "ole_vml.docx"
    doc = Document()
    doc.add_heading("硬件框图与公式", level=1)

    rid_visio = _add_image_part(doc, "visio_preview.png", _TINY_PNG, "image/png")
    rid_eq = _add_image_part(doc, "eq_preview.png", _TINY_PNG, "image/png")
    rid_vml = _add_image_part(doc, "legacy_vml.png", _TINY_PNG, "image/png")
    rid_tbl_ole = _add_image_part(doc, "tbl_visio.png", _TINY_PNG, "image/png")

    # 1. 段落中的 Visio OLE + MathType OLE
    p1 = doc.add_paragraph("系统架构如下：")
    p1._element.append(
        parse_xml(
            f"""
            <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                 xmlns:v="urn:schemas-microsoft-com:vml"
                 xmlns:o="urn:schemas-microsoft-com:office:office"
                 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <w:object>
                <v:shape id="_x0000_i1025"><v:imagedata r:id="{rid_visio}"/></v:shape>
                <o:OLEObject Type="Embed" ProgID="Visio.Drawing.15"/>
              </w:object>
            </w:r>
            """
        )
    )
    p1._element.append(
        parse_xml(
            f"""
            <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                 xmlns:v="urn:schemas-microsoft-com:vml"
                 xmlns:o="urn:schemas-microsoft-com:office:office"
                 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <w:object>
                <v:shape id="_x0000_i1026"><v:imagedata r:id="{rid_eq}"/></v:shape>
                <o:OLEObject Type="Embed" ProgID="Equation.DSMT4"/>
              </w:object>
            </w:r>
            """
        )
    )

    # 2. 旧版 w:pict + mc:AlternateContent（Choice 有 drawing，Fallback 有 pict，不能重复计数）
    p2 = doc.add_paragraph()
    p2._element.append(
        parse_xml(
            f"""
            <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                 xmlns:v="urn:schemas-microsoft-com:vml"
                 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <w:pict><v:shape><v:imagedata r:id="{rid_vml}"/></v:shape></w:pict>
            </w:r>
            """
        )
    )
    p2._element.append(
        parse_xml(
            f"""
            <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                 xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
                 xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
                 xmlns:v="urn:schemas-microsoft-com:vml"
                 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <mc:AlternateContent>
                <mc:Choice Requires="wps">
                  <w:drawing><a:blip r:embed="{rid_vml}"/></w:drawing>
                </mc:Choice>
                <mc:Fallback>
                  <w:pict><v:shape><v:imagedata r:id="{rid_vml}"/></v:shape></w:pict>
                </mc:Fallback>
              </mc:AlternateContent>
            </w:r>
            """
        )
    )

    # 3. 表格合并单元格内嵌 Visio OLE（合并后只能提取 1 次）
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).merge(tbl.cell(1, 0))
    tbl.cell(0, 0).paragraphs[0]._element.append(
        parse_xml(
            f"""
            <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                 xmlns:v="urn:schemas-microsoft-com:vml"
                 xmlns:o="urn:schemas-microsoft-com:office:office"
                 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <w:object>
                <v:shape><v:imagedata r:id="{rid_tbl_ole}"/></v:shape>
                <o:OLEObject Type="Embed" ProgID="Visio.Drawing.11"/>
              </w:object>
            </w:r>
            """
        )
    )
    tbl.cell(0, 1).text = "说明A"
    tbl.cell(1, 1).text = "说明B"
    doc.save(str(docx_path))

    info = inspect(str(docx_path))
    assert info["status"] == "ok"
    assert info["image_count"] == 5  # visio + eq + vml + drawing(deduped alt) + table ole(deduped merge)
    assert info["ole_object_count"] == 3
    assert info["ole_objects"] == {
        "Visio.Drawing.15": 1,
        "Equation.DSMT4": 1,
        "Visio.Drawing.11": 1,
    }

    res = get_content(str(docx_path), heading="硬件框图与公式", format="json")
    meta = json.loads(res[0].text)
    assert meta["sections"][0]["image_count"] == 5
    imgs = res[1:]
    assert len(imgs) == 5
    contexts = [getattr(img, "context", "") for img in imgs]
    assert any("[Visio.Drawing.15]" in c for c in contexts)
    assert any("[Equation.DSMT4]" in c for c in contexts)
    assert any("Table 0 [Visio.Drawing.11]" in c for c in contexts)


def test_metafile_helpers_and_graceful_fallback(tmp_path):
    """验证 metafile 判定、缩放计算以及栅格化失败时的非阻断告警降级。"""
    assert is_metafile("image/x-emf", "")
    assert is_metafile("image/x-wmf", "")
    assert is_metafile("application/octet-stream", "/word/media/image1.emf")
    assert not is_metafile("image/png", "/word/media/image1.png")

    # 小公式 100x40 自动 3x 放大；大图 2000x1000 封顶到 2400
    assert _compute_target_size(100, 40, scale=None, max_dim=2400) == (300, 120)
    assert _compute_target_size(2000, 1000, scale=None, max_dim=2400) == (2400, 1200)

    docx_path = tmp_path / "emf_fallback.docx"
    doc = Document()
    rid_emf = _add_image_part(doc, "broken.emf", b"fake-emf-bytes", "image/x-emf")
    p = doc.add_paragraph("含 EMF 预览图")
    p._element.append(
        parse_xml(
            f"""
            <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                 xmlns:v="urn:schemas-microsoft-com:vml"
                 xmlns:o="urn:schemas-microsoft-com:office:office"
                 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <w:object>
                <v:shape><v:imagedata r:id="{rid_emf}"/></v:shape>
                <o:OLEObject Type="Embed" ProgID="Visio.Drawing.15"/>
              </w:object>
            </w:r>
            """
        )
    )
    doc.save(str(docx_path))

    with patch("carrot_mcp_office.word.metafile_to_png", side_effect=RuntimeError("no gdiplus")):
        res = get_content(str(docx_path), paragraph=0)
    meta = json.loads(res[0].text)
    assert meta["status"] == "ok"
    assert len(res) == 1  # 无崩溃，仅返回文本与告警
    assert "warnings" in meta
    assert "Visio.Drawing.15" in meta["warnings"][0]


@pytest.mark.skipif(sys.platform != "win32", reason="GDI+ metafile rasterization is Windows-only")
def test_windows_gdiplus_emf_to_png_roundtrip(tmp_path):
    """在 Windows 上用真实 GDI 生成 EMF 并通过 GDI+ 栅格化为合法 PNG，端到端验证。"""
    emf_bytes = _create_minimal_emf_bytes()
    png_bytes = metafile_to_png(emf_bytes, ext=".emf")
    assert png_bytes.startswith(_PNG_SIG)
    assert len(png_bytes) > 100

    # 嵌入 docx 通过 get_content 读取并自动转换
    docx_path = tmp_path / "real_emf.docx"
    doc = Document()
    rid = _add_image_part(doc, "visio1.emf", emf_bytes, "image/x-emf")
    p = doc.add_paragraph("实测 Visio EMF")
    p._element.append(
        parse_xml(
            f"""
            <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                 xmlns:v="urn:schemas-microsoft-com:vml"
                 xmlns:o="urn:schemas-microsoft-com:office:office"
                 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <w:object>
                <v:shape><v:imagedata r:id="{rid}"/></v:shape>
                <o:OLEObject Type="Embed" ProgID="Visio.Drawing.15"/>
              </w:object>
            </w:r>
            """
        )
    )
    doc.save(str(docx_path))

    res = get_content(str(docx_path), paragraph=0)
    meta = json.loads(res[0].text)
    assert meta["status"] == "ok"
    assert "warnings" not in meta
    assert len(res) == 2
    assert res[1].mimeType == "image/png"
    assert base64.b64decode(res[1].data).startswith(_PNG_SIG)

    # 损坏字节流与空字节流应显式抛错且不泄漏资源
    with pytest.raises(ValueError, match="Empty metafile"):
        metafile_to_png(b"", ext=".emf")
    with pytest.raises(RuntimeError):
        metafile_to_png(b"not-a-valid-emf-stream", ext=".emf")


def test_omml_edge_cases_and_delimiters():
    """验证 m:d 缺省逗号、Unicode 定界符、空底数、多公式 oMathPara 及常见高级结构。"""
    # m:d 省略 sepChr 默认逗号（ECMA-376 §22.1.2.24）
    delim_xml = """
    <m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
      <m:d>
        <m:e><m:r><m:t>a</m:t></m:r></m:e>
        <m:e><m:r><m:t>b</m:t></m:r></m:e>
      </m:d>
    </m:oMath>
    """
    assert omml_to_latex(parse_xml(delim_xml)) == r"\left(a, b\right)"

    # Unicode 定界符 ⟨x⟩y（严格校验控制字后有空格，不粘连为 \langlex / \rangley）
    angle_xml = """
    <m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"
             xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
      <m:d><m:dPr><m:begChr m:val="⟨"/><m:endChr m:val="⟩"/></m:dPr><m:e><m:r><m:t>x</m:t></m:r></m:e></m:d>
      <m:r><m:t>y</m:t></m:r>
      <w:del><m:r><m:t>DEL_INNER</m:t></m:r></w:del>
    </m:oMath>
    """
    assert omml_to_latex(parse_xml(angle_xml)) == r"\left\langle x\right\rangle y"

    # lin/noBar 分式、带次根号、空底数上标
    misc_xml = """
    <m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
      <m:f><m:fPr><m:type m:val="lin"/></m:fPr><m:num><m:r><m:t>a</m:t></m:r></m:num><m:den><m:r><m:t>b</m:t></m:r></m:den></m:f>
      <m:r><m:t>+</m:t></m:r>
      <m:f><m:fPr><m:type m:val="noBar"/></m:fPr><m:num><m:r><m:t>n</m:t></m:r></m:num><m:den><m:r><m:t>k</m:t></m:r></m:den></m:f>
      <m:r><m:t>+</m:t></m:r>
      <m:rad><m:deg><m:r><m:t>3</m:t></m:r></m:deg><m:e><m:r><m:t>y</m:t></m:r></m:e></m:rad>
      <m:sSup><m:e/><m:sup><m:r><m:t>2</m:t></m:r></m:sup></m:sSup>
    </m:oMath>
    """
    out = omml_to_latex(parse_xml(misc_xml))
    assert "(a)/(b)" in out
    assert r"\binom{n}{k}" in out
    assert r"\sqrt[3]{y}" in out
    assert "{}^{2}" in out

    # 多 m:oMath 的 m:oMathPara 以 \\ 分隔
    multi_para_xml = """
    <m:oMathPara xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
      <m:oMath><m:r><m:t>a=1</m:t></m:r></m:oMath>
      <m:oMath><m:r><m:t>b=2</m:t></m:r></m:oMath>
    </m:oMathPara>
    """
    assert omml_to_latex(parse_xml(multi_para_xml)) == r"a=1 \\ b=2"


def test_section_visual_image_order_and_unlinked_ole(tmp_path):
    """验证章节内「段落图 → 表格图 → 段落图」视觉顺序严格一致，以及无预览图 OLE 与断链图片口径。"""
    docx_path = tmp_path / "order_and_ole.docx"
    doc = Document()
    doc.add_heading("视觉顺序测试", level=1)

    rid_p1 = _add_image_part(doc, "p1.png", _TINY_PNG, "image/png")
    rid_tbl = _add_image_part(doc, "tbl.png", _TINY_PNG, "image/png")
    rid_p2 = _add_image_part(doc, "p2.png", _TINY_PNG, "image/png")

    p1 = doc.add_paragraph("第一段")
    p1._element.append(
        parse_xml(
            f"""
            <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                 xmlns:v="urn:schemas-microsoft-com:vml"
                 xmlns:o="urn:schemas-microsoft-com:office:office"
                 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <w:object>
                <v:shape><v:imagedata r:id="{rid_p1}"/></v:shape>
                <o:OLEObject Type="Embed" ProgID="Visio.First"/>
              </w:object>
            </w:r>
            """
        )
    )

    tbl = doc.add_table(rows=1, cols=1)
    tbl.cell(0, 0).paragraphs[0]._element.append(
        parse_xml(
            f"""
            <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                 xmlns:v="urn:schemas-microsoft-com:vml"
                 xmlns:o="urn:schemas-microsoft-com:office:office"
                 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <w:object>
                <v:shape><v:imagedata r:id="{rid_tbl}"/></v:shape>
                <o:OLEObject Type="Embed" ProgID="Visio.MiddleTable"/>
              </w:object>
            </w:r>
            """
        )
    )

    p2 = doc.add_paragraph("第二段")
    p2._element.append(
        parse_xml(
            f"""
            <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                 xmlns:v="urn:schemas-microsoft-com:vml"
                 xmlns:o="urn:schemas-microsoft-com:office:office"
                 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <w:object>
                <v:shape><v:imagedata r:id="{rid_p2}"/></v:shape>
                <o:OLEObject Type="Embed" ProgID="Visio.Last"/>
              </w:object>
            </w:r>
            """
        )
    )
    # 无预览图的 OLE + 断链 rId（inspect.image_count 应排除断链与无预览图）
    p2._element.append(
        parse_xml(
            """
            <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                 xmlns:o="urn:schemas-microsoft-com:office:office">
              <w:object><o:OLEObject Type="Embed" ProgID="Package.NoPreview"/></w:object>
            </w:r>
            """
        )
    )
    p2._element.append(
        parse_xml(
            """
            <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                 xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
                 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <w:drawing><a:blip r:embed="rIdMissing999"/></w:drawing>
            </w:r>
            """
        )
    )
    doc.save(str(docx_path))

    info = inspect(str(docx_path))
    assert info["image_count"] == 3
    assert info["ole_object_count"] == 4
    assert info["ole_objects"]["Package.NoPreview"] == 1

    res = get_content(str(docx_path), heading="视觉顺序测试", format="json")
    meta = json.loads(res[0].text)
    assert meta["sections"][0]["image_count"] == 3
    assert any("Package.NoPreview" in w for w in meta.get("warnings", []))
    contexts = [getattr(img, "context", "") for img in res[1:]]
    assert len(contexts) == 3
    assert "[Visio.First]" in contexts[0]
    assert "Table 0 [Visio.MiddleTable]" in contexts[1]
    assert "[Visio.Last]" in contexts[2]


def test_omml_in_heading_textbox_header_and_deleted_revision(tmp_path):
    """验证标题、文本框、页眉中的 OMML 公式均可读取，且修订删除 <w:del> 与多 mc:Choice 不重复/误提。"""
    docx_path = tmp_path / "omml_locations.docx"
    doc = Document()

    # 页眉含公式
    doc.sections[0].header.paragraphs[0]._element.append(
        parse_xml(
            """
            <m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
              <m:r><m:t>HeaderMath=1</m:t></m:r>
            </m:oMath>
            """
        )
    )

    # 标题含公式
    h = doc.add_heading("章节 ", level=1)
    h._element.append(
        parse_xml(
            """
            <m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
              <m:r><m:t>α+β</m:t></m:r>
            </m:oMath>
            """
        )
    )

    # 段落含：文本框内公式 + 修订删除公式 + 多 mc:Choice
    p = doc.add_paragraph("正文")
    p._element.append(
        parse_xml(
            """
            <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                 xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
                 xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
              <w:drawing>
                <wps:txbx>
                  <w:txbxContent>
                    <w:p>
                      <w:r><w:t>框内公式 </w:t></w:r>
                      <m:oMath><m:r><m:t>k=2</m:t></m:r></m:oMath>
                    </w:p>
                  </w:txbxContent>
                </wps:txbx>
              </w:drawing>
            </w:r>
            """
        )
    )
    p._element.append(
        parse_xml(
            """
            <w:del xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                   xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
              <m:oMath><m:r><m:t>DELETED_FORMULA</m:t></m:r></m:oMath>
            </w:del>
            """
        )
    )
    p._element.append(
        parse_xml(
            """
            <mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
                                 xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                                 xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
              <mc:Choice Requires="c1"><m:oMath><m:r><m:t>ChoiceOne</m:t></m:r></m:oMath></mc:Choice>
              <mc:Choice Requires="c2"><m:oMath><m:r><m:t>ChoiceTwoDup</m:t></m:r></m:oMath></mc:Choice>
            </mc:AlternateContent>
            """
        )
    )
    doc.save(str(docx_path))

    outline = get_outline(str(docx_path))
    assert outline["status"] == "ok"
    assert r"\alpha +\beta" in outline["flat"][0]["title"]

    info = inspect(str(docx_path))
    # 标题(1) + 文本框(1) + ChoiceOne(1) = 3；排除 DELETED_FORMULA 与 ChoiceTwoDup
    assert info["math_count"] == 3
    assert "$HeaderMath=1$" in info["headers"][0]["text"]

    res = get_content(str(docx_path), section=0, format="markdown")
    md = json.loads(res[0].text)["markdown"]
    assert "$k=2$" in md
    assert "$ChoiceOne$" in md
    assert "ChoiceTwoDup" not in md
    assert "DELETED_FORMULA" not in md
    assert grep(str(docx_path), "HeaderMath=1")["count"] == 1
