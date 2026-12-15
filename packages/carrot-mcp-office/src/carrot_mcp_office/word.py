"""Word tools for carrot-mcp-office using python-docx."""

from __future__ import annotations

import base64
import json
import os
import re

from docx import Document
from docx.shared import Inches, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from mcp.types import ImageContent, TextContent

from carrot_mcp_office._mcp import mcp, _save_and_return
from carrot_mcp_office._format import render_table_markdown, parse_index_range
from carrot_mcp_office._metafile import is_metafile, metafile_to_png
from carrot_mcp_office._omml import extract_paragraph_text_with_math
from carrot_mcp_office.convert import ensure_docx_format, format_lock_error, readable_file_path, reject_legacy_write

_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_R_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_MC_NS = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_V_NS = "{urn:schemas-microsoft-com:vml}"
_O_NS = "{urn:schemas-microsoft-com:office:office}"
_M_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"

_HEADING_PATTERN = re.compile(r"^(?:heading|标题)\s*([1-9]|１|２|３|４|５|６|７|８|９)$", re.IGNORECASE)
_FULLWIDTH_DIGIT_MAP = {
    "１": 1, "２": 2, "３": 3, "４": 4, "５": 5,
    "６": 6, "７": 7, "８": 8, "９": 9,
}


def _open_or_create_document(path: str) -> Document:
    """Open existing document or create a new one."""
    if os.path.exists(path):
        return Document(path)
    doc = Document()
    doc.save(path)
    return Document(path)


def _open_doc_readonly(path: str) -> Document:
    """打开只读 Word 文档；若被 Word 占锁则自动通过临时快照副本打开。"""
    with readable_file_path(path) as read_path:
        return Document(read_path)


def _get_para_text(para) -> str:
    """提取段落完整文本（包含内联/块级 OMML 公式转换后的 LaTeX）。"""
    return extract_paragraph_text_with_math(para._element)


def _get_cell_text(cell) -> str:
    """提取表格单元格文本（保留段落换行并转换单元格内 OMML 公式）。"""
    return "\n".join(_get_para_text(p) for p in cell.paragraphs)


def _count_omath_in_element(elem) -> int:
    """统计元素内有效 m:oMath 数量（跳过 mc:Fallback 与修订删除节点避免重复/误计）。"""
    alt_tag = f"{_MC_NS}AlternateContent"
    choice_tag = f"{_MC_NS}Choice"
    fallback_tag = f"{_MC_NS}Fallback"
    del_tag = f"{_NS}del"
    move_from_tag = f"{_NS}moveFrom"
    omath_tag = f"{_M_NS}oMath"
    count = 0

    def _walk(node) -> None:
        nonlocal count
        tag = node.tag
        if tag in (fallback_tag, del_tag, move_from_tag):
            return
        if tag == alt_tag:
            before = count
            for child in node:
                if child.tag == choice_tag:
                    _walk(child)
                    if count > before:
                        break
            if count == before:
                for child in node:
                    if child.tag == fallback_tag:
                        for sub in child:
                            _walk(sub)
            return
        if tag == omath_tag:
            count += 1
            return
        for child in node:
            _walk(child)

    _walk(elem)
    return count


def _collect_media_refs(elem) -> list[dict]:
    """递归收集元素内的图片与 OLE 预览图引用（DrawingML、VML w:pict、OLE w:object），严格遵循 mc:AlternateContent 去重。"""
    refs: list[dict] = []
    alt_tag = f"{_MC_NS}AlternateContent"
    choice_tag = f"{_MC_NS}Choice"
    fallback_tag = f"{_MC_NS}Fallback"
    del_tag = f"{_NS}del"
    move_from_tag = f"{_NS}moveFrom"
    object_tag = f"{_NS}object"
    blip_tag = f"{_A_NS}blip"
    imagedata_tag = f"{_V_NS}imagedata"
    ole_tag = f"{_O_NS}OLEObject"
    r_embed_attr = f"{_R_NS}embed"
    r_id_attr = f"{_R_NS}id"

    def _walk(node, out: list[dict]) -> None:
        tag = node.tag
        if tag in (fallback_tag, del_tag, move_from_tag):
            return
        if tag == alt_tag:
            choice_refs: list[dict] = []
            for child in node:
                if child.tag == choice_tag:
                    _walk(child, choice_refs)
                    if choice_refs:
                        break
            if choice_refs:
                out.extend(choice_refs)
            else:
                for child in node:
                    if child.tag == fallback_tag:
                        for sub in child:
                            _walk(sub, out)
            return
        if tag == object_tag:
            ole_el = node.find(f".//{ole_tag}")
            prog_id = ole_el.get("ProgID") if ole_el is not None else None
            added = False
            for img_el in node.findall(f".//{imagedata_tag}"):
                rid = img_el.get(r_id_attr)
                if rid:
                    out.append({"rId": rid, "kind": "ole", "prog_id": prog_id})
                    added = True
            if not added:
                # 无预览图或 imagedata 缺少 r:id 的 OLE 对象也保留计数占位，供 inspect 统计
                out.append({"rId": None, "kind": "ole", "prog_id": prog_id})
            return
        if tag == blip_tag:
            rid = node.get(r_embed_attr)
            if rid:
                out.append({"rId": rid, "kind": "image", "prog_id": None})
            return
        if tag == imagedata_tag:
            rid = node.get(r_id_attr)
            if rid:
                out.append({"rId": rid, "kind": "vml_image", "prog_id": None})
            return
        for child in node:
            _walk(child, out)

    _walk(elem, refs)
    return refs


def _extract_images_from_element(elem, part) -> tuple[list[tuple[bytes, str, str | None]], list[str]]:
    """提取元素内的所有图片与 OLE 预览图；EMF/WMF 自动栅格化为 PNG。

    Returns:
        (images, warnings)
        images: list of (img_bytes, mime_type, label) where label is OLE ProgID or None.
    """
    images: list[tuple[bytes, str, str | None]] = []
    warnings: list[str] = []

    for ref in _collect_media_refs(elem):
        rid = ref["rId"]
        label = ref["prog_id"]
        if not rid:
            if label:
                warnings.append(f"OLE object '{label}' has no preview image")
            continue
        rel = part.rels.get(rid)
        if rel is None or rel.is_external:
            continue
        img_part = rel.target_part
        img_bytes = img_part.blob
        content_type = img_part.content_type or "image/png"
        partname = str(getattr(img_part, "partname", ""))

        if is_metafile(content_type, partname):
            ext = ".wmf" if ("wmf" in content_type.lower() or partname.lower().endswith(".wmf")) else ".emf"
            try:
                img_bytes = metafile_to_png(img_bytes, ext=ext)
                content_type = "image/png"
            except Exception as exc:
                tag = f" ({label})" if label else ""
                warnings.append(f"Skipped metafile preview{tag} [{ext}]: {exc}")
                continue

        images.append((img_bytes, content_type, label))

    return images, warnings


def _extract_images_from_table(table) -> tuple[list[tuple[bytes, str, str | None]], list[str]]:
    """提取表格所有去重单元格中的图片与 OLE 预览图。"""
    images: list[tuple[bytes, str, str | None]] = []
    warnings: list[str] = []
    seen_tc: set = set()
    for row in table.rows:
        for cell in row.cells:
            if cell._tc in seen_tc:
                continue
            seen_tc.add(cell._tc)
            c_imgs, c_warns = _extract_images_from_element(cell._tc, table.part)
            images.extend(c_imgs)
            warnings.extend(c_warns)
    return images, warnings


def _extract_para_textboxes(para) -> list[str]:
    """提取段落内嵌文本框（w:txbxContent）的纯文本列表。

    - 遇到 mc:AlternateContent 时优先提取 mc:Choice，仅当 Choice 无文本框时回退 mc:Fallback。
    - 保留文本框内的软换行（w:br/w:cr）与制表符（w:tab），避免文字粘连。
    """
    results: list[str] = []
    alt_tag = f"{_MC_NS}AlternateContent"
    choice_tag = f"{_MC_NS}Choice"
    fallback_tag = f"{_MC_NS}Fallback"
    del_tag = f"{_NS}del"
    move_from_tag = f"{_NS}moveFrom"
    txbx_tag = f"{_NS}txbxContent"
    p_tag = f"{_NS}p"

    def _collect_para_text(p_el) -> str:
        # 复用统一段落提取器，确保文本框内的 OMML 公式与软换行/制表符一并保留
        return extract_paragraph_text_with_math(p_el).strip()

    def _walk(elem, out: list[str]) -> None:
        tag = elem.tag
        if tag in (del_tag, move_from_tag):
            return
        if tag == alt_tag:
            choice_out: list[str] = []
            for child in elem:
                if child.tag == choice_tag:
                    _walk(child, choice_out)
                    if choice_out:
                        break
            if choice_out:
                out.extend(choice_out)
            else:
                for child in elem:
                    if child.tag == fallback_tag:
                        _walk(child, out)
            return
        if tag == txbx_tag:
            lines: list[str] = []
            for p_el in elem.findall(f".//{p_tag}"):
                # 跳过嵌套在更深层 txbxContent 或 mc:Fallback 中的段落
                parent = p_el.getparent()
                skip_p = False
                while parent is not None and parent is not elem:
                    if parent.tag == txbx_tag or parent.tag == fallback_tag:
                        skip_p = True
                        break
                    parent = parent.getparent()
                if skip_p:
                    continue
                text = _collect_para_text(p_el)
                if text:
                    lines.append(text)
            if lines:
                out.append("\n".join(lines))
            # 继续递归子节点，提取嵌套的更深层文本框
            for child in elem:
                _walk(child, out)
            return
        for child in elem:
            _walk(child, out)

    _walk(para._element, results)
    return results


def _extract_container_text(container) -> str:
    """提取页眉/页脚容器中的段落、文本框与表格文本（含 OMML 公式，水平与垂直合并单元格均去重）。"""
    lines: list[str] = []
    for p in container.paragraphs:
        txt = _get_para_text(p).strip()
        if txt:
            lines.append(txt)
        for tb in _extract_para_textboxes(p):
            lines.append(tb)
    for tbl in container.tables:
        seen_tc: set = set()
        for row in tbl.rows:
            cells_txt: list[str] = []
            for cell in row.cells:
                if cell._tc in seen_tc:
                    continue
                seen_tc.add(cell._tc)
                c_txt = _get_cell_text(cell).strip()
                if c_txt:
                    cells_txt.append(c_txt)
            if cells_txt:
                lines.append(" | ".join(cells_txt))
    return "\n".join(lines)


def _extract_headers_footers(doc: Document) -> tuple[list[dict], list[dict]]:
    """提取文档去重后的非空页眉与页脚（含首页不同与奇偶页变体，跳过继承上一节的重复节）。"""
    headers: list[dict] = []
    footers: list[dict] = []
    odd_even = bool(getattr(doc.settings, "odd_and_even_pages_header_footer", False))

    for s_idx, sec in enumerate(doc.sections):
        if s_idx == 0 or not sec.header.is_linked_to_previous:
            h_text = _extract_container_text(sec.header)
            if h_text:
                headers.append({"section_index": s_idx, "text": h_text})
        if s_idx == 0 or not sec.footer.is_linked_to_previous:
            f_text = _extract_container_text(sec.footer)
            if f_text:
                footers.append({"section_index": s_idx, "text": f_text})

        if sec.different_first_page_header_footer:
            if s_idx == 0 or not sec.first_page_header.is_linked_to_previous:
                h_text = _extract_container_text(sec.first_page_header)
                if h_text:
                    headers.append({"section_index": s_idx, "variant": "first_page", "text": h_text})
            if s_idx == 0 or not sec.first_page_footer.is_linked_to_previous:
                f_text = _extract_container_text(sec.first_page_footer)
                if f_text:
                    footers.append({"section_index": s_idx, "variant": "first_page", "text": f_text})

        if odd_even:
            if s_idx == 0 or not sec.even_page_header.is_linked_to_previous:
                h_text = _extract_container_text(sec.even_page_header)
                if h_text:
                    headers.append({"section_index": s_idx, "variant": "even_page", "text": h_text})
            if s_idx == 0 or not sec.even_page_footer.is_linked_to_previous:
                f_text = _extract_container_text(sec.even_page_footer)
                if f_text:
                    footers.append({"section_index": s_idx, "variant": "even_page", "text": f_text})

    return headers, footers


def _handle_docx(path: str) -> tuple[str, dict | None]:
    """Ensure docx format for read-only tools (auto-converts .doc to cache dir)."""
    resolved, err = ensure_docx_format(path)
    if err:
        return path, {"status": "error", "message": err}
    return resolved, None


def _handle_docx_write(path: str) -> dict | None:
    """Reject legacy .doc writes and guide caller to convert_legacy."""
    return reject_legacy_write(path)


@mcp.tool()
def inspect(path: str) -> dict:
    """Inspect document structure (paragraphs, tables, images, OLE objects, math formulas, textboxes, headers/footers, styles).

    Args:
        path: Absolute path to the .doc/.docx file.
    """
    try:
        orig_path = path
        resolved_path, err = _handle_docx(path)
        if err:
            return err
        doc = _open_doc_readonly(resolved_path)
        non_empty_paras = sum(1 for p in doc.paragraphs if _get_para_text(p).strip())
        tables = [{"index": i, "rows": len(t.rows), "cols": len(t.columns)} for i, t in enumerate(doc.tables)]
        image_count = 0
        ole_object_count = 0
        ole_objects: dict[str, int] = {}
        math_count = 0
        textbox_count = 0

        def _tally_refs(refs: list[dict], part) -> None:
            nonlocal image_count, ole_object_count
            for ref in refs:
                rid = ref["rId"]
                if rid:
                    rel = part.rels.get(rid)
                    if rel is not None and not rel.is_external:
                        image_count += 1
                if ref["kind"] == "ole":
                    ole_object_count += 1
                    prog = ref["prog_id"] or "Unknown"
                    ole_objects[prog] = ole_objects.get(prog, 0) + 1

        for p in doc.paragraphs:
            _tally_refs(_collect_media_refs(p._element), p.part)
            math_count += _count_omath_in_element(p._element)
            textbox_count += len(_extract_para_textboxes(p))

        for t in doc.tables:
            seen_tc: set = set()
            for row in t.rows:
                for cell in row.cells:
                    if cell._tc in seen_tc:
                        continue
                    seen_tc.add(cell._tc)
                    _tally_refs(_collect_media_refs(cell._tc), t.part)
                    math_count += _count_omath_in_element(cell._tc)

        headers, footers = _extract_headers_footers(doc)
        styles = list(dict.fromkeys(p.style.name for p in doc.paragraphs))
        return {
            "status": "ok",
            "path": orig_path,
            "total_paragraphs": len(doc.paragraphs),
            "non_empty_paragraphs": non_empty_paras,
            "table_count": len(doc.tables),
            "image_count": image_count,
            "ole_object_count": ole_object_count,
            "ole_objects": ole_objects,
            "math_count": math_count,
            "textbox_count": textbox_count,
            "headers": headers,
            "footers": footers,
            "styles_used": styles,
            "tables": tables,
        }
    except PermissionError as e:
        return {"status": "error", "message": format_lock_error(path, e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@mcp.tool()
def insert_para(path: str, text: str | list[str], index: int | None = None) -> dict:
    """Insert one or more paragraphs at the specified position.

    If text contains newlines ('\\n') or is passed as a list of strings,
    it will be inserted as multiple consecutive paragraphs in visual order.

    Args:
        path: Absolute path to the .docx file (convert .doc via convert_legacy first).
        text: Paragraph text (multi-line string or list of strings).
        index: Position (0-based) to insert at. None appends at end.
    """
    try:
        err = _handle_docx_write(path)
        if err:
            return err
        doc = _open_or_create_document(path)

        if isinstance(text, list):
            lines = [line for item in text for line in str(item).split("\n")]
        else:
            lines = str(text).split("\n")

        if not lines:
            lines = [""]

        inserted_indices = []
        if index is None or index >= len(doc.paragraphs):
            for line in lines:
                doc.add_paragraph(line)
                inserted_indices.append(len(doc.paragraphs) - 1)
        else:
            ref_para = doc.paragraphs[index]
            for line_offset, line in enumerate(lines):
                new_para = doc.add_paragraph(line)
                ref_para._element.addprevious(new_para._element)
                inserted_indices.append(index + line_offset)

        doc.save(path)
        return _save_and_return(
            path,
            "insert_para",
            {
                "status": "ok",
                "text": text,
                "inserted_count": len(lines),
                "index": inserted_indices[0] if inserted_indices else 0,
                "indices": inserted_indices,
            },
        )
    except PermissionError as e:
        return {"status": "error", "message": format_lock_error(path, e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@mcp.tool()
def modify_para(path: str, index: int, text: str) -> dict:
    """Modify an existing paragraph's text.

    Args:
        path: Absolute path to the .docx file (convert .doc via convert_legacy first).
        index: Paragraph index (0-based).
        text: New text content.
    """
    try:
        err = _handle_docx_write(path)
        if err:
            return err
        doc = Document(path)
        if index < 0 or index >= len(doc.paragraphs):
            return {"status": "error", "message": f"Paragraph index {index} out of range (0-{len(doc.paragraphs)-1})"}
        para = doc.paragraphs[index]
        old_text = para.text
        for run in para.runs:
            run.text = ""
        if para.runs:
            para.runs[0].text = text
        else:
            para.text = text
        doc.save(path)
        return _save_and_return(path, "modify_para", {"status": "ok", "index": index, "old_text": old_text, "new_text": text})
    except PermissionError as e:
        return {"status": "error", "message": format_lock_error(path, e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@mcp.tool()
def format_para(
    path: str,
    index: int,
    style: str | None = None,
    alignment: str | None = None,
    bold: bool | None = None,
    italic: bool | None = None,
    font_size: int | None = None,
    font_color: str | None = None,
) -> dict:
    """Format a paragraph.

    Args:
        path: Absolute path to the .docx file (convert .doc via convert_legacy first).
        index: Paragraph index (0-based).
        style: Style name (e.g. "Heading 1", "Normal", "Title").
        alignment: Text alignment (left, center, right, justify).
        bold: Bold text.
        italic: Italic text.
        font_size: Font size in points.
        font_color: Font color as hex string (e.g. "FF0000").
    """
    try:
        err = _handle_docx_write(path)
        if err:
            return err
        doc = Document(path)
        if index < 0 or index >= len(doc.paragraphs):
            return {"status": "error", "message": f"Paragraph index {index} out of range (0-{len(doc.paragraphs)-1})"}
        para = doc.paragraphs[index]
        if style:
            try:
                para.style = doc.styles[style]
            except KeyError:
                return {"status": "error", "message": f"Style '{style}' not found"}
        if alignment:
            align_map = {
                "left": WD_ALIGN_PARAGRAPH.LEFT,
                "center": WD_ALIGN_PARAGRAPH.CENTER,
                "right": WD_ALIGN_PARAGRAPH.RIGHT,
                "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
            }
            if alignment not in align_map:
                return {"status": "error", "message": f"Invalid alignment '{alignment}'. Use: left, center, right, justify"}
            para.alignment = align_map[alignment]
        # Ensure paragraph has at least one run to receive formatting
        if not para.runs and para.text:
            raw_text = para.text
            para.text = ""
            para.add_run(raw_text)
        elif not para.runs and (bold is not None or italic is not None or font_size or font_color):
            para.add_run("")

        for run in para.runs:
            if bold is not None:
                run.bold = bold
            if italic is not None:
                run.italic = italic
            if font_size:
                run.font.size = Inches(font_size / 72)
            if font_color:
                run.font.color.rgb = RGBColor.from_string(font_color)
        doc.save(path)
        return _save_and_return(path, "format_para", {"status": "ok", "index": index})
    except PermissionError as e:
        return {"status": "error", "message": format_lock_error(path, e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@mcp.tool()
def delete_para(path: str, index: int) -> dict:
    """Delete a paragraph.

    Args:
        path: Absolute path to the .docx file (convert .doc via convert_legacy first).
        index: Paragraph index (0-based).
    """
    try:
        err = _handle_docx_write(path)
        if err:
            return err
        doc = Document(path)
        if index < 0 or index >= len(doc.paragraphs):
            return {"status": "error", "message": f"Paragraph index {index} out of range (0-{len(doc.paragraphs)-1})"}
        para = doc.paragraphs[index]
        parent = para._element.getparent()
        parent.remove(para._element)
        doc.save(path)
        return _save_and_return(path, "delete_para", {"status": "ok", "index": index})
    except PermissionError as e:
        return {"status": "error", "message": format_lock_error(path, e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@mcp.tool()
def insert_table(path: str, rows: int, cols: int, data: list[list] | None = None, index: int | None = None) -> dict:
    """Insert a table.

    Args:
        path: Absolute path to the .docx file (convert .doc via convert_legacy first).
        rows: Number of rows.
        cols: Number of columns.
        data: Optional 2D array of cell values.
        index: Position (0-based) to insert at. None appends at end.
    """
    try:
        err = _handle_docx_write(path)
        if err:
            return err
        doc = _open_or_create_document(path)
        if data and (len(data) != rows or any(len(row) != cols for row in data)):
            return {"status": "error", "message": "Data dimensions don't match rows/cols"}
        ref_table = None
        if index is not None and index < len(doc.tables):
            ref_table = doc.tables[index]
        table = doc.add_table(rows=rows, cols=cols)
        if data:
            for r_idx, row in enumerate(data):
                for c_idx, val in enumerate(row):
                    table.rows[r_idx].cells[c_idx].text = str(val) if val is not None else ""
        if ref_table is not None:
            ref_table._element.addprevious(table._element)
        doc.save(path)
        return _save_and_return(path, "insert_table", {"status": "ok", "rows": rows, "cols": cols, "index": index if index is not None else len(doc.tables) - 1})
    except PermissionError as e:
        return {"status": "error", "message": format_lock_error(path, e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@mcp.tool()
def modify_table(path: str, table_index: int, row: int, col: int, text: str) -> dict:
    """Modify a table cell.

    Args:
        path: Absolute path to the .docx file (convert .doc via convert_legacy first).
        table_index: Table index (0-based).
        row: Row index (0-based).
        col: Column index (0-based).
        text: New cell text.
    """
    try:
        err = _handle_docx_write(path)
        if err:
            return err
        doc = Document(path)
        if table_index < 0 or table_index >= len(doc.tables):
            return {"status": "error", "message": f"Table index {table_index} out of range (0-{len(doc.tables)-1})"}
        table = doc.tables[table_index]
        if row < 0 or row >= len(table.rows):
            return {"status": "error", "message": f"Row {row} out of range (0-{len(table.rows)-1})"}
        if col < 0 or col >= len(table.columns):
            return {"status": "error", "message": f"Column {col} out of range (0-{len(table.columns)-1})"}
        old_text = table.rows[row].cells[col].text
        table.rows[row].cells[col].text = text
        doc.save(path)
        return _save_and_return(path, "modify_table", {"status": "ok", "table_index": table_index, "row": row, "col": col, "old_text": old_text, "new_text": text})
    except PermissionError as e:
        return {"status": "error", "message": format_lock_error(path, e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@mcp.tool()
def format_table(path: str, table_index: int, style: str | None = None) -> dict:
    """Format a table.

    Args:
        path: Absolute path to the .docx file (convert .doc via convert_legacy first).
        table_index: Table index (0-based).
        style: Table style name (e.g. "Table Grid", "Light Shading").
    """
    try:
        err = _handle_docx_write(path)
        if err:
            return err
        doc = Document(path)
        if table_index < 0 or table_index >= len(doc.tables):
            return {"status": "error", "message": f"Table index {table_index} out of range (0-{len(doc.tables)-1})"}
        table = doc.tables[table_index]
        if style:
            try:
                table.style = doc.styles[style]
            except KeyError:
                return {"status": "error", "message": f"Style '{style}' not found"}
        doc.save(path)
        return _save_and_return(path, "format_table", {"status": "ok", "table_index": table_index, "style": style})
    except PermissionError as e:
        return {"status": "error", "message": format_lock_error(path, e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@mcp.tool()
def delete_table(path: str, table_index: int) -> dict:
    """Delete a table.

    Args:
        path: Absolute path to the .docx file (convert .doc via convert_legacy first).
        table_index: Table index (0-based).
    """
    try:
        err = _handle_docx_write(path)
        if err:
            return err
        doc = Document(path)
        if table_index < 0 or table_index >= len(doc.tables):
            return {"status": "error", "message": f"Table index {table_index} out of range (0-{len(doc.tables)-1})"}
        table = doc.tables[table_index]
        parent = table._element.getparent()
        parent.remove(table._element)
        doc.save(path)
        return _save_and_return(path, "delete_table", {"status": "ok", "table_index": table_index})
    except PermissionError as e:
        return {"status": "error", "message": format_lock_error(path, e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@mcp.tool()
def get_table(
    path: str,
    table_index: int,
    row_range: list | int | str | None = None,
    format: str = "markdown",
) -> dict:
    """Read table content as Markdown table or 2D array, with optional row filtering.

    Args:
        path: Absolute path to the .doc/.docx file.
        table_index: Table index (0-based).
        row_range: Optional row indices or range to slice (e.g. "0-10", "0, 5-8", [0, 2]).
                   If row 0 (header) is present and not explicitly included, it is
                   automatically included at the top for context in markdown mode.
        format: Output format, either "markdown" (default) or "json".
    """
    try:
        orig_path = path
        resolved_path, err = _handle_docx(path)
        if err:
            return err
        doc = _open_doc_readonly(resolved_path)
        if table_index < 0 or table_index >= len(doc.tables):
            return {"status": "error", "message": f"Table index {table_index} out of range (0-{len(doc.tables)-1})"}
        table = doc.tables[table_index]
        all_data = [[_get_cell_text(cell) for cell in row.cells] for row in table.rows]

        if row_range is not None:
            selected_rows = parse_index_range(row_range, len(all_data) - 1)
            if 0 not in selected_rows and len(all_data) > 0 and format == "markdown":
                selected_rows = [0] + selected_rows
            data = [all_data[i] for i in selected_rows if 0 <= i < len(all_data)]
        else:
            data = all_data

        res = {
            "status": "ok",
            "path": orig_path,
            "table_index": table_index,
            "total_rows": len(all_data),
            "rows": len(data),
            "cols": len(data[0]) if data else 0,
        }
        if format == "markdown":
            res["markdown"] = render_table_markdown(data)
        else:
            res["data"] = data
        return res
    except PermissionError as e:
        return {"status": "error", "message": format_lock_error(path, e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@mcp.tool()
def insert_image(path: str, image_path: str, index: int | None = None, width: float | None = None) -> dict:
    """Insert an image into the document.

    Args:
        path: Absolute path to the .docx file (convert .doc via convert_legacy first).
        image_path: Absolute path to the image file.
        index: Paragraph position (0-based) to insert at. None appends at end.
        width: Image width in inches. None uses original size.
    """
    try:
        err = _handle_docx_write(path)
        if err:
            return err
        doc = _open_or_create_document(path)
        if index is None or index >= len(doc.paragraphs):
            para = doc.add_paragraph()
        else:
            ref_para = doc.paragraphs[index]
            para = doc.add_paragraph()
            ref_para._element.addprevious(para._element)
        run = para.add_run()
        if width:
            run.add_picture(image_path, width=Inches(width))
        else:
            run.add_picture(image_path)
        doc.save(path)
        return _save_and_return(path, "insert_image", {"status": "ok", "image_path": image_path, "index": index})
    except PermissionError as e:
        return {"status": "error", "message": format_lock_error(path, e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@mcp.tool()
def delete_image(path: str, image_index: int) -> dict:
    """Delete an inline image by its occurrence index.

    Args:
        path: Absolute path to the .docx file (convert .doc via convert_legacy first).
        image_index: Image occurrence index (0-based, counting across all paragraphs).
    """
    try:
        err = _handle_docx_write(path)
        if err:
            return err
        doc = Document(path)
        current_index = 0
        for para in doc.paragraphs:
            for run in para.runs:
                drawings = run._element.findall(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}drawing")
                for drawing in drawings:
                    if current_index == image_index:
                        parent = drawing.getparent()
                        parent.remove(drawing)
                        doc.save(path)
                        return _save_and_return(path, "delete_image", {"status": "ok", "image_index": image_index})
                    current_index += 1
        return {"status": "error", "message": f"Image index {image_index} out of range (found {current_index} images)"}
    except PermissionError as e:
        return {"status": "error", "message": format_lock_error(path, e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


def _heading_level(style_name: str) -> int | None:
    """Return heading level (1-9) from style name, or None if not a heading.

    Supports English ('Heading 1', 'heading 1', 'Heading1') and
    Chinese ('标题 1', '标题1', '标题 １') style names.
    """
    if not style_name:
        return None
    m = _HEADING_PATTERN.match(style_name.strip())
    if m:
        digit_str = m.group(1)
        if digit_str in _FULLWIDTH_DIGIT_MAP:
            return _FULLWIDTH_DIGIT_MAP[digit_str]
        try:
            return int(digit_str)
        except ValueError:
            return None
    return None


def _build_style_outline_map(doc: Document) -> dict[str, int]:
    """Map style names and style IDs to their effective outline level (1-9).

    Scans doc.styles for explicit <w:outlineLvl> elements in style definitions,
    and falls back to standard localized heading patterns.
    """
    style_map: dict[str, int] = {}
    try:
        for s in doc.styles:
            # 1. Check if style XML has explicit <w:outlineLvl>
            try:
                pPr = s._element.pPr
                if pPr is not None:
                    lvl_elem = pPr.find(f".//{_NS}outlineLvl")
                    if lvl_elem is not None:
                        val = lvl_elem.get(f"{_NS}val")
                        if val is not None and val.isdigit():
                            lvl = int(val) + 1
                            if 1 <= lvl <= 9:
                                style_map[s.name] = lvl
                                if s.style_id:
                                    style_map[s.style_id] = lvl
                                continue
            except Exception:
                pass

            # 2. Check localized / built-in heading name pattern
            lvl = _heading_level(s.name) or (_heading_level(s.style_id) if s.style_id else None)
            if lvl is not None:
                style_map[s.name] = lvl
                if s.style_id:
                    style_map[s.style_id] = lvl
    except Exception:
        pass
    return style_map


def _get_paragraph_outline_level(para, style_map: dict[str, int]) -> int | None:
    """Get the effective outline level (1-9) for a paragraph.

    1. Checks direct paragraph property override (<w:pPr><w:outlineLvl w:val="N"/></w:pPr>).
    2. Checks inherited style outline level from styles.xml (via style_map).
    3. Falls back to style name pattern matching.
    """
    # 1. Direct paragraph property override
    try:
        pPr = para._element.pPr
        if pPr is not None:
            lvl_elem = pPr.find(f".//{_NS}outlineLvl")
            if lvl_elem is not None:
                val = lvl_elem.get(f"{_NS}val")
                if val is not None and val.isdigit():
                    lvl = int(val) + 1
                    if 1 <= lvl <= 9:
                        return lvl
    except Exception:
        pass

    # 2. Inherited from style map
    if para.style:
        if para.style.name in style_map:
            return style_map[para.style.name]
        if para.style.style_id in style_map:
            return style_map[para.style.style_id]
        lvl = _heading_level(para.style.name) or (_heading_level(para.style.style_id) if para.style.style_id else None)
        if lvl is not None:
            return lvl

    return None


def _flatten_outline(nodes: list[dict]) -> list[dict]:
    """Flatten outline tree into a list with parent tracking."""
    result = []
    for node in nodes:
        result.append({
            "level": node["level"],
            "title": node["title"],
            "index": node["index"],
            "parent": node.get("parent"),
        })
        if node.get("children"):
            result.extend(_flatten_outline(node["children"]))
    return result


def _extract_images_from_para(para) -> tuple[list[tuple[bytes, str, str | None]], list[str]]:
    """Extract (image_bytes, mime_type, label) from a paragraph (DrawingML, VML, and OLE previews)."""
    return _extract_images_from_element(para._element, para.part)


_parse_sections = parse_index_range


@mcp.tool()
def get_outline(path: str) -> dict:
    """Get document outline (heading hierarchy).

    Returns both a hierarchical tree and a flat list of headings (Heading 1-9).
    Each node contains: level, title, index (paragraph position), parent.

    To fetch section content, pass the flat array's 0-based position indices
    to get_content. For example, if flat returns:
      [{"level":1,"title":"Intro","index":0}, {"level":2,"title":"A","index":3}]
    Then sections=[0, 1] fetches "Intro" and "A".

    Args:
        path: Absolute path to the .doc/.docx file.
    """
    try:
        orig_path = path
        resolved_path, err = _handle_docx(path)
        if err:
            return err
        doc = _open_doc_readonly(resolved_path)
        style_map = _build_style_outline_map(doc)
        headings = []
        for i, para in enumerate(doc.paragraphs):
            level = _get_paragraph_outline_level(para, style_map)
            if level is not None:
                headings.append({"level": level, "title": _get_para_text(para), "index": i})

        stack: list[dict] = []
        tree: list[dict] = []
        for h in headings:
            node = {"level": h["level"], "title": h["title"], "index": h["index"], "children": []}
            while stack and stack[-1]["level"] >= h["level"]:
                stack.pop()
            if stack:
                node["parent"] = stack[-1]["title"]
                stack[-1]["children"].append(node)
            else:
                tree.append(node)
            stack.append(node)

        flat = _flatten_outline(tree)
        return {
            "status": "ok",
            "path": orig_path,
            "outline": tree,
            "flat": flat,
            "count": len(flat),
        }
    except PermissionError as e:
        return {"status": "error", "message": format_lock_error(path, e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


def _get_element_heading_paths(doc: Document) -> tuple[dict[int, list[str]], dict[int, list[str]]]:
    """Map paragraph indices and table indices to their hierarchical heading path.

    Returns:
        (para_heading_paths, table_heading_paths)
        where para_heading_paths is {para_index: ["Heading 1", "Heading 2", ...]}
        and table_heading_paths is {table_index: ["Heading 1", "Heading 2", ...]}
    """
    p_map = {p._element: i for i, p in enumerate(doc.paragraphs)}
    t_map = {t._element: i for i, t in enumerate(doc.tables)}
    style_map = _build_style_outline_map(doc)

    para_paths: dict[int, list[str]] = {}
    table_paths: dict[int, list[str]] = {}

    heading_stack: list[dict] = []  # [{"level": int, "title": str}]

    for child in doc.element.body:
        if child in p_map:
            p_idx = p_map[child]
            p = doc.paragraphs[p_idx]
            level = _get_paragraph_outline_level(p, style_map)
            p_text = _get_para_text(p).strip()
            if level is not None and p_text:
                while heading_stack and heading_stack[-1]["level"] >= level:
                    heading_stack.pop()
                heading_stack.append({"level": level, "title": p_text})
            para_paths[p_idx] = [h["title"] for h in heading_stack]
        elif child in t_map:
            t_idx = t_map[child]
            table_paths[t_idx] = [h["title"] for h in heading_stack]

    return para_paths, table_paths


@mcp.tool()
def get_content(
    path: str,
    section: list | int | str | None = None,
    paragraph: list | int | str | None = None,
    heading: str | None = None,
    format: str = "markdown",
) -> list:
    """Get content for specific outline sections, paragraphs, or heading titles.

    Use get_outline or heading names to fetch section content including
    paragraphs (and embedded textboxes), tables, and images.
    Images are returned as ImageContent attachments (not embedded in JSON).

    Args:
        path: Absolute path to the .doc/.docx file.
        section: Indices into the `flat` array returned by get_outline. Accepts:
            - int: single index, e.g. 0
            - str: range or comma-separated list, e.g. "0-9" or "0-4,6,8"
            - list: array of int/str, e.g. [0, 2, 5] or ["0-4,6,8"]
        paragraph: Direct paragraph indices (0-based position in the document).
            Accepts same format as section.
        heading: Heading title to search and fetch content for. Performs exact
            match first, then case-insensitive substring match.
        format: Output presentation format:
            - "markdown" (default): Clean high-density Markdown text for reading.
            - "json": Full structured metadata (indices, styles, ranges) for editing.

    Returns:
        list[TextContent | ImageContent] — first element is JSON metadata
        containing Markdown content or structured section data, followed by image attachments.
    """
    try:
        orig_path = path
        resolved_path, err = _handle_docx(path)
        if err:
            return [TextContent(type="text", text=json.dumps(err))]
        mode_count = sum(1 for m in (section, paragraph, heading) if m is not None)
        if mode_count != 1:
            return [TextContent(type="text", text=json.dumps({"status": "error", "message": "Must provide exactly one of 'section', 'paragraph', or 'heading'"}))]

        doc = _open_doc_readonly(resolved_path)
        result: list = []

        if paragraph is not None:
            para_indices = _parse_sections(paragraph, len(doc.paragraphs) - 1)
            paragraphs = []
            para_texts_for_md = []
            img_idx = 0
            out_of_range = []
            media_warnings: list[str] = []
            for p_idx in para_indices:
                if p_idx < 0 or p_idx >= len(doc.paragraphs):
                    out_of_range.append(p_idx)
                    continue
                para = doc.paragraphs[p_idx]
                para_text = _get_para_text(para)
                textboxes = _extract_para_textboxes(para)
                if para_text.strip() or textboxes:
                    if para_text.strip():
                        para_texts_for_md.append(para_text.strip())
                    for tb in textboxes:
                        para_texts_for_md.append("\n".join(f"> [文本框] {line}" for line in tb.splitlines()))
                    p_entry: dict = {"index": p_idx, "text": para_text, "style": para.style.name}
                    if textboxes:
                        p_entry["textboxes"] = textboxes
                    paragraphs.append(p_entry)
                p_imgs, p_warns = _extract_images_from_para(para)
                media_warnings.extend(p_warns)
                for img_bytes, mime, label in p_imgs:
                    tag = f" [{label}]" if label else ""
                    result.append(ImageContent(
                        type="image",
                        data=base64.b64encode(img_bytes).decode(),
                        mimeType=mime,
                        context=f"Paragraph {p_idx}{tag}, image {img_idx}",
                    ))
                    img_idx += 1
            meta: dict = {
                "status": "ok",
                "path": orig_path,
                "mode": "paragraph",
                "count": len(paragraphs),
            }
            if format == "json":
                meta["paragraphs"] = paragraphs
            else:
                meta["markdown"] = "\n\n".join(para_texts_for_md)
            if out_of_range:
                meta["warning"] = f"Paragraphs out of range (0-{len(doc.paragraphs)-1}): {out_of_range}"
            if media_warnings:
                meta["warnings"] = media_warnings
            result.insert(0, TextContent(type="text", text=json.dumps(meta, ensure_ascii=False)))
            return result

        style_map = _build_style_outline_map(doc)
        headings = []
        for i, para in enumerate(doc.paragraphs):
            level = _get_paragraph_outline_level(para, style_map)
            if level is not None:
                headings.append({"level": level, "title": _get_para_text(para), "index": i})

        stack: list[dict] = []
        tree: list[dict] = []
        for h in headings:
            node = {"level": h["level"], "title": h["title"], "index": h["index"], "children": []}
            while stack and stack[-1]["level"] >= h["level"]:
                stack.pop()
            if stack:
                node["parent"] = stack[-1]["title"]
                stack[-1]["children"].append(node)
            else:
                tree.append(node)
            stack.append(node)

        flat = _flatten_outline(tree)

        if heading is not None:
            query = heading.strip().lower()
            exact_matches = [i for i, node in enumerate(flat) if node["title"].strip().lower() == query]
            if len(exact_matches) == 1:
                sec_indices = [exact_matches[0]]
            elif len(exact_matches) > 1:
                sec_indices = exact_matches
            else:
                sub_matches = [i for i, node in enumerate(flat) if query in node["title"].strip().lower()]
                if len(sub_matches) == 1:
                    sec_indices = [sub_matches[0]]
                elif len(sub_matches) > 1:
                    candidates = [{"section": i, "title": flat[i]["title"], "level": flat[i]["level"]} for i in sub_matches]
                    return [TextContent(type="text", text=json.dumps({
                        "status": "error",
                        "message": f"Multiple sections matched heading '{heading}'. Please specify exact title or section index.",
                        "candidates": candidates,
                    }, ensure_ascii=False))]
                else:
                    return [TextContent(type="text", text=json.dumps({
                        "status": "error",
                        "message": f"No section found matching heading '{heading}'",
                    }, ensure_ascii=False))]
        else:
            sec_indices = _parse_sections(section, len(flat) - 1)

        sections_meta = []
        section_markdowns = []
        out_of_range = []
        media_warnings: list[str] = []

        p_elem_map = {p._element: (i, p) for i, p in enumerate(doc.paragraphs)}
        t_elem_map = {t._element: (i, t) for i, t in enumerate(doc.tables)}

        for sec_idx in sec_indices:
            if sec_idx < 0 or sec_idx >= len(flat):
                out_of_range.append(sec_idx)
                continue

            sec_node = flat[sec_idx]
            start_p_idx = sec_node["index"]
            start_elem = doc.paragraphs[start_p_idx]._element

            end_p_idx = len(doc.paragraphs)
            end_elem = None
            for k in range(sec_idx + 1, len(flat)):
                if flat[k]["level"] <= sec_node["level"]:
                    end_p_idx = flat[k]["index"]
                    end_elem = doc.paragraphs[end_p_idx]._element
                    break

            paragraphs = []
            tables = []
            sec_md_parts = []
            prefix = "#" * min(6, sec_node["level"])
            sec_md_parts.append(f"{prefix} {sec_node['title']}")
            img_idx = 0

            # 单次按文档视觉顺序遍历，同步收集段落、表格、文本框与图片，确保图片顺序与正文完全一致
            in_section = False
            for child in doc.element.body:
                if child is start_elem:
                    in_section = True
                    if child in p_elem_map:
                        j, start_para = p_elem_map[child]
                        start_text = _get_para_text(start_para)
                        start_tbs = _extract_para_textboxes(start_para)
                        if start_text.strip() or start_tbs:
                            p_entry = {"index": j, "text": start_text, "style": start_para.style.name}
                            if start_tbs:
                                p_entry["textboxes"] = start_tbs
                            paragraphs.append(p_entry)
                        for tb in start_tbs:
                            sec_md_parts.append("\n".join(f"> [文本框] {line}" for line in tb.splitlines()))
                        p_imgs, p_warns = _extract_images_from_para(start_para)
                        media_warnings.extend(p_warns)
                        for img_bytes, mime, label in p_imgs:
                            tag = f" [{label}]" if label else ""
                            result.append(ImageContent(
                                type="image",
                                data=base64.b64encode(img_bytes).decode(),
                                mimeType=mime,
                                context=f"Section {sec_idx} ({sec_node['title']}){tag}, image {img_idx}",
                            ))
                            img_idx += 1
                    continue
                if end_elem is not None and child is end_elem:
                    break
                if not in_section:
                    continue

                if child in p_elem_map:
                    j, para = p_elem_map[child]
                    para_text = _get_para_text(para)
                    textboxes = _extract_para_textboxes(para)
                    if para_text.strip() or textboxes:
                        p_entry = {"index": j, "text": para_text, "style": para.style.name}
                        if textboxes:
                            p_entry["textboxes"] = textboxes
                        paragraphs.append(p_entry)
                    if para_text.strip():
                        sec_md_parts.append(para_text.strip())
                    for tb in textboxes:
                        sec_md_parts.append("\n".join(f"> [文本框] {line}" for line in tb.splitlines()))
                    p_imgs, p_warns = _extract_images_from_para(para)
                    media_warnings.extend(p_warns)
                    for img_bytes, mime, label in p_imgs:
                        tag = f" [{label}]" if label else ""
                        result.append(ImageContent(
                            type="image",
                            data=base64.b64encode(img_bytes).decode(),
                            mimeType=mime,
                            context=f"Section {sec_idx} ({sec_node['title']}){tag}, image {img_idx}",
                        ))
                        img_idx += 1
                elif child in t_elem_map:
                    t_idx, tbl = t_elem_map[child]
                    rows = [[_get_cell_text(cell) for cell in row.cells] for row in tbl.rows]
                    tables.append({"table_index": t_idx, "rows": len(rows), "cols": len(rows[0]) if rows else 0, "data": rows})
                    tbl_md = render_table_markdown(rows)
                    if tbl_md:
                        sec_md_parts.append(tbl_md)
                    t_imgs, t_warns = _extract_images_from_table(tbl)
                    media_warnings.extend(t_warns)
                    for img_bytes, mime, label in t_imgs:
                        tag = f" [{label}]" if label else ""
                        result.append(ImageContent(
                            type="image",
                            data=base64.b64encode(img_bytes).decode(),
                            mimeType=mime,
                            context=f"Section {sec_idx} ({sec_node['title']}), Table {t_idx}{tag}, image {img_idx}",
                        ))
                        img_idx += 1

            sec_entry: dict = {
                "section": sec_idx,
                "title": sec_node["title"],
                "level": sec_node["level"],
                "paragraph_range": [start_p_idx, end_p_idx - 1],
                "image_count": img_idx,
                "paragraphs": paragraphs,
                "tables": tables,
            }
            sections_meta.append(sec_entry)
            section_markdowns.append("\n\n".join(sec_md_parts))

        meta = {
            "status": "ok",
            "path": orig_path,
            "mode": "heading" if heading is not None else "section",
            "count": len(sec_indices),
        }
        if format == "json":
            meta["sections"] = sections_meta
        else:
            meta["markdown"] = "\n\n---\n\n".join(section_markdowns)

        if out_of_range:
            meta["warning"] = f"Sections out of range (0-{len(flat)-1}): {out_of_range}"
        if media_warnings:
            meta["warnings"] = media_warnings
        result.insert(0, TextContent(type="text", text=json.dumps(meta, ensure_ascii=False)))
        return result
    except PermissionError as e:
        return [TextContent(type="text", text=json.dumps({"status": "error", "message": format_lock_error(path, e)}))]
    except Exception as e:
        return [TextContent(type="text", text=json.dumps({"status": "error", "message": str(e)}))]


@mcp.tool()
def grep(path: str, pattern: str, regex: bool = False) -> dict:
    """Search for exact substring or regex across paragraphs, textboxes, tables, and headers/footers.

    Searches across all document paragraphs, embedded textboxes, table cells, and deduplicated headers/footers.
    Returns matched items with their enclosing heading path (chapter hierarchy),
    table headers, and surrounding context.

    Args:
        path: Absolute path to the .doc/.docx file.
        pattern: Substring to match (case-insensitive) or regex pattern.
        regex: If true, treat pattern as a Python regular expression.
    """
    try:
        orig_path = path
        resolved_path, err = _handle_docx(path)
        if err:
            return err
        doc = _open_doc_readonly(resolved_path)
        if regex:
            regex_pattern = re.compile(pattern, re.IGNORECASE)
            def _match(text: str) -> bool:
                return bool(regex_pattern.search(text))
        else:
            def _match(text: str) -> bool:
                return pattern.lower() in text.lower()

        para_paths, table_paths = _get_element_heading_paths(doc)
        matches = []

        # 1. Search paragraphs (including OMML formulas) & embedded textboxes
        para_texts = [_get_para_text(p) for p in doc.paragraphs]
        for i, para in enumerate(doc.paragraphs):
            p_text = para_texts[i]
            if p_text.strip() and _match(p_text):
                ctx_before = [para_texts[j] for j in range(max(0, i - 1), i) if para_texts[j].strip()]
                ctx_after = [para_texts[j] for j in range(i + 1, min(len(doc.paragraphs), i + 2)) if para_texts[j].strip()]
                matches.append({
                    "type": "paragraph",
                    "index": i,
                    "text": p_text,
                    "style": para.style.name,
                    "heading_path": para_paths.get(i, []),
                    "context_before": ctx_before,
                    "context_after": ctx_after,
                })
            for tb_text in _extract_para_textboxes(para):
                if _match(tb_text):
                    matches.append({
                        "type": "textbox",
                        "paragraph_index": i,
                        "text": tb_text,
                        "heading_path": para_paths.get(i, []),
                    })

        # 2. Search tables
        for t_idx, table in enumerate(doc.tables):
            if not table.rows:
                continue
            header = [_get_cell_text(cell).strip() for cell in table.rows[0].cells]
            t_heading_path = table_paths.get(t_idx, [])

            for r_idx, row in enumerate(table.rows):
                row_texts = [_get_cell_text(cell).strip() for cell in row.cells]
                matched_cols = [c_idx for c_idx, cell_text in enumerate(row_texts) if _match(cell_text)]
                if matched_cols:
                    matches.append({
                        "type": "table",
                        "table_index": t_idx,
                        "row_index": r_idx,
                        "matched_col": matched_cols[0],
                        "matched_text": row_texts[matched_cols[0]],
                        "heading_path": t_heading_path,
                        "header": header,
                        "row_data": row_texts,
                    })

        # 3. Search headers & footers (deduplicated across linked sections)
        headers, footers = _extract_headers_footers(doc)
        for h in headers:
            if _match(h["text"]):
                item = {
                    "type": "header",
                    "section_index": h["section_index"],
                    "text": h["text"],
                }
                if "variant" in h:
                    item["variant"] = h["variant"]
                matches.append(item)
        for f in footers:
            if _match(f["text"]):
                item = {
                    "type": "footer",
                    "section_index": f["section_index"],
                    "text": f["text"],
                }
                if "variant" in f:
                    item["variant"] = f["variant"]
                matches.append(item)

        return {
            "status": "ok",
            "path": orig_path,
            "pattern": pattern,
            "regex": regex,
            "total_paragraphs": len(doc.paragraphs),
            "total_tables": len(doc.tables),
            "matches": matches,
            "count": len(matches),
        }
    except re.error as e:
        return {"status": "error", "message": f"Invalid regex: {e}"}
    except PermissionError as e:
        return {"status": "error", "message": format_lock_error(path, e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}
