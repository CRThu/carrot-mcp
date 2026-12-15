"""Pure-XML converter from Word Office Math Markup Language (OMML) to LaTeX."""

from __future__ import annotations

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_M_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
_MC_NS = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"

# 常见数学 Unicode 符号到标准 LaTeX 命令映射（保持公式可读且兼容 KaTeX/LaTeX）
_SYMBOL_MAP: dict[str, str] = {
    "×": r"\times ",
    "÷": r"\div ",
    "±": r"\pm ",
    "∓": r"\mp ",
    "≤": r"\le ",
    "≥": r"\ge ",
    "≠": r"\ne ",
    "≈": r"\approx ",
    "≡": r"\equiv ",
    "∞": r"\infty ",
    "·": r"\cdot ",
    "⋅": r"\cdot ",
    "→": r"\to ",
    "←": r"\leftarrow ",
    "⇒": r"\Rightarrow ",
    "⇔": r"\Leftrightarrow ",
    "∂": r"\partial ",
    "∇": r"\nabla ",
    "∑": r"\sum ",
    "∏": r"\prod ",
    "∫": r"\int ",
    "∬": r"\iint ",
    "∭": r"\iiint ",
    "∮": r"\oint ",
    "√": r"\sqrt ",
    "∈": r"\in ",
    "∉": r"\notin ",
    "⊂": r"\subset ",
    "⊆": r"\subseteq ",
    "∪": r"\cup ",
    "∩": r"\cap ",
    "∀": r"\forall ",
    "∃": r"\exists ",
    "°": r"^{\circ}",
    "α": r"\alpha ",
    "β": r"\beta ",
    "γ": r"\gamma ",
    "δ": r"\delta ",
    "ε": r"\varepsilon ",
    "ϵ": r"\epsilon ",
    "ζ": r"\zeta ",
    "η": r"\eta ",
    "θ": r"\theta ",
    "λ": r"\lambda ",
    "μ": r"\mu ",
    "ν": r"\nu ",
    "ξ": r"\xi ",
    "π": r"\pi ",
    "ρ": r"\rho ",
    "σ": r"\sigma ",
    "τ": r"\tau ",
    "φ": r"\varphi ",
    "ϕ": r"\phi ",
    "χ": r"\chi ",
    "ψ": r"\psi ",
    "ω": r"\omega ",
    "Γ": r"\Gamma ",
    "Δ": r"\Delta ",
    "Θ": r"\Theta ",
    "Λ": r"\Lambda ",
    "Π": r"\Pi ",
    "Σ": r"\Sigma ",
    "Φ": r"\Phi ",
    "Ψ": r"\Psi ",
    "Ω": r"\Omega ",
}

_NARY_MAP: dict[str, str] = {
    "∫": r"\int",
    "∬": r"\iint",
    "∭": r"\iiint",
    "∮": r"\oint",
    "∑": r"\sum",
    "∏": r"\prod",
    "∐": r"\coprod",
    "⋃": r"\bigcup",
    "⋂": r"\bigcap",
    "⋁": r"\bigvee",
    "⋀": r"\bigwedge",
}

_ACCENT_MAP: dict[str, str] = {
    "\u0302": r"\hat",
    "^": r"\hat",
    "\u0304": r"\bar",
    "\u0305": r"\bar",
    "¯": r"\bar",
    "\u20d7": r"\vec",
    "→": r"\vec",
    "\u0303": r"\tilde",
    "~": r"\tilde",
    "\u0307": r"\dot",
    "\u0308": r"\ddot",
    "\u030c": r"\check",
    "\u0306": r"\breve",
}

_KNOWN_FUNCS = {
    "sin", "cos", "tan", "cot", "sec", "csc",
    "arcsin", "arccos", "arctan", "sinh", "cosh", "tanh",
    "log", "ln", "lg", "exp", "lim", "min", "max", "sup", "inf", "det", "gcd", "mod",
}

_DELIM_ESCAPE = {
    "{": r"\{",
    "}": r"\}",
    "": ".",
    "⟨": r"\langle",
    "⟩": r"\rangle",
    "〈": r"\langle",
    "〉": r"\rangle",
    "⌊": r"\lfloor",
    "⌋": r"\rfloor",
    "⌈": r"\lceil",
    "⌉": r"\rceil",
    "‖": r"\|",
}


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _m_val(pr_elem, child_local: str, default: str | None = None) -> str | None:
    if pr_elem is None:
        return default
    child = pr_elem.find(f"{_M_NS}{child_local}")
    if child is None:
        return default
    val = child.get(f"{_M_NS}val")
    return default if val is None else val


def _translate_math_text(text: str) -> str:
    out: list[str] = []
    for ch in text:
        mapped = _SYMBOL_MAP.get(ch)
        out.append(mapped if mapped is not None else ch)
    return "".join(out)


def _children_latex(elem) -> str:
    return "".join(_node_to_latex(child) for child in elem)


def _child_elem_latex(parent, local: str) -> str:
    node = parent.find(f"{_M_NS}{local}")
    if node is None:
        return ""
    return _children_latex(node).strip()


def _format_delim(ch: str, is_left: bool) -> str:
    tok = _DELIM_ESCAPE.get(ch, ch)
    prefix = r"\left" if is_left else r"\right"
    # 字母结尾的 TeX 控制字（如 \langle / \rangle）必须补尾随空格，避免与紧邻变量粘连成非法命令
    suffix = " " if (tok.startswith("\\") and tok[-1:].isalpha()) else ""
    return f"{prefix}{tok}{suffix}"


def _format_script_base(base: str) -> str:
    """格式化上下标底数：空底数补 {} 避免附着前序符号，多字符底数加花括号。"""
    if not base:
        return "{}"
    return f"{{{base}}}" if len(base) > 1 else base


def _node_to_latex(node) -> str:
    """递归将单个 OMML 节点转为 LaTeX 片段。"""
    tag = node.tag
    if tag in (f"{_W_NS}del", f"{_W_NS}moveFrom", f"{_MC_NS}Fallback"):
        return ""
    if tag == f"{_MC_NS}AlternateContent":
        choice_tag = f"{_MC_NS}Choice"
        fallback_tag = f"{_MC_NS}Fallback"
        for child in node:
            if child.tag == choice_tag:
                res = _children_latex(child)
                if res.strip():
                    return res
        for child in node:
            if child.tag == fallback_tag:
                return _children_latex(child)
        return ""

    name = _local_name(tag)

    # 属性节点直接跳过
    if name.endswith("Pr") or name in ("ctrlPr", "argPr", "mcs", "mc"):
        return ""

    if name == "t":
        return _translate_math_text(node.text or "")

    if name == "oMathPara":
        # 块级公式容器内若有多个 m:oMath，用 \\ 分隔避免直接粘连
        maths = [omml_to_latex(m) for m in node.findall(f"{_M_NS}oMath")]
        maths = [expr for expr in maths if expr]
        if len(maths) > 1:
            return r" \\ ".join(maths)
        if len(maths) == 1:
            return maths[0]
        return _children_latex(node)

    if name in ("r", "e", "oMath", "box", "borderBox", "phant"):
        return _children_latex(node)

    if name == "f":
        fpr = node.find(f"{_M_NS}fPr")
        ftype = _m_val(fpr, "type", "bar")
        num = _child_elem_latex(node, "num")
        den = _child_elem_latex(node, "den")
        if ftype == "lin":
            return f"({num})/({den})"
        if ftype == "noBar":
            return rf"\binom{{{num}}}{{{den}}}"
        return rf"\frac{{{num}}}{{{den}}}"

    if name == "sSup":
        base = _child_elem_latex(node, "e")
        sup = _child_elem_latex(node, "sup")
        return f"{_format_script_base(base)}^{{{sup}}}"

    if name == "sSub":
        base = _child_elem_latex(node, "e")
        sub = _child_elem_latex(node, "sub")
        return f"{_format_script_base(base)}_{{{sub}}}"

    if name == "sSubSup":
        base = _child_elem_latex(node, "e")
        sub = _child_elem_latex(node, "sub")
        sup = _child_elem_latex(node, "sup")
        return f"{_format_script_base(base)}_{{{sub}}}^{{{sup}}}"

    if name == "sPre":
        base = _child_elem_latex(node, "e")
        sub = _child_elem_latex(node, "sub")
        sup = _child_elem_latex(node, "sup")
        return f"{{}}_{{{sub}}}^{{{sup}}}{{{base}}}"

    if name == "rad":
        deg = _child_elem_latex(node, "deg")
        body = _child_elem_latex(node, "e")
        if deg:
            return rf"\sqrt[{deg}]{{{body}}}"
        return rf"\sqrt{{{body}}}"

    if name == "nary":
        npr = node.find(f"{_M_NS}naryPr")
        ch = _m_val(npr, "chr", "∫") or "∫"
        op = _NARY_MAP.get(ch, _translate_math_text(ch).strip() or r"\int")
        sub = _child_elem_latex(node, "sub")
        sup = _child_elem_latex(node, "sup")
        body = _child_elem_latex(node, "e")
        parts = [op]
        if sub:
            parts.append(f"_{{{sub}}}")
        if sup:
            parts.append(f"^{{{sup}}}")
        if body:
            parts.append(f" {body}")
        return "".join(parts)

    if name == "d":
        dpr = node.find(f"{_M_NS}dPr")
        beg = _m_val(dpr, "begChr", "(")
        end = _m_val(dpr, "endChr", ")")
        # ECMA-376 §22.1.2.24: m:sepChr 省略时默认分隔符为逗号 ","
        sep = _m_val(dpr, "sepChr", ",")
        items = [_children_latex(e).strip() for e in node.findall(f"{_M_NS}e")]
        if sep == ",":
            inner = ", ".join(items)
        elif sep:
            inner = f" {sep} ".join(items)
        else:
            inner = " ".join(items)
        return f"{_format_delim(beg if beg is not None else '(', True)}{inner}{_format_delim(end if end is not None else ')', False)}"

    if name == "m":
        rows: list[str] = []
        for mr in node.findall(f"{_M_NS}mr"):
            cells = [_children_latex(e).strip() for e in mr.findall(f"{_M_NS}e")]
            rows.append(" & ".join(cells))
        return r"\begin{matrix} " + r" \\ ".join(rows) + r" \end{matrix}"

    if name == "eqArr":
        lines = [_children_latex(e).strip() for e in node.findall(f"{_M_NS}e")]
        return r"\begin{aligned} " + r" \\ ".join(lines) + r" \end{aligned}"

    if name == "func":
        fname = _child_elem_latex(node, "fName").strip()
        body = _child_elem_latex(node, "e")
        if fname in _KNOWN_FUNCS:
            fname = f"\\{fname}"
        return f"{fname} {body}".strip()

    if name == "limLow":
        base = _child_elem_latex(node, "e").strip()
        lim = _child_elem_latex(node, "lim").strip()
        if base in _KNOWN_FUNCS:
            return rf"\{base}_{{{lim}}}"
        return rf"\underset{{{lim}}}{{{base}}}"

    if name == "limUpp":
        base = _child_elem_latex(node, "e").strip()
        lim = _child_elem_latex(node, "lim").strip()
        return rf"\overset{{{lim}}}{{{base}}}"

    if name == "acc":
        apr = node.find(f"{_M_NS}accPr")
        ch = _m_val(apr, "chr", "\u0302") or "\u0302"
        cmd = _ACCENT_MAP.get(ch, r"\hat")
        body = _child_elem_latex(node, "e")
        return f"{cmd}{{{body}}}"

    if name == "bar":
        bpr = node.find(f"{_M_NS}barPr")
        pos = _m_val(bpr, "pos", "top")
        body = _child_elem_latex(node, "e")
        cmd = r"\underline" if pos == "bot" else r"\overline"
        return f"{cmd}{{{body}}}"

    if name == "groupChr":
        gpr = node.find(f"{_M_NS}groupChrPr")
        pos = _m_val(gpr, "pos", "bot")
        body = _child_elem_latex(node, "e")
        cmd = r"\overbrace" if pos == "top" else r"\underbrace"
        return f"{cmd}{{{body}}}"

    # 未知 OMML 节点保守递归，确保不丢内部文本
    return _children_latex(node)


def omml_to_latex(elem) -> str:
    """将 m:oMath 或 m:oMathPara 节点转为清理后的 LaTeX 字符串（不含外层 $ 定界符）。"""
    raw = _node_to_latex(elem)
    # 折叠多余空格，避免符号映射后出现连续空白
    return " ".join(raw.split()).strip()


def extract_paragraph_text_with_math(p_elem) -> str:
    """按文档顺序提取 <w:p> 的完整文本，并将内联/块级 OMML 公式转为 $...$ / $$...$$。

    同时跳过 mc:Fallback 与 w:txbxContent，防止文本框与兼容回退内容重复污染正文。
    """
    parts: list[str] = []
    alt_tag = f"{_MC_NS}AlternateContent"
    choice_tag = f"{_MC_NS}Choice"
    fallback_tag = f"{_MC_NS}Fallback"
    txbx_tag = f"{_W_NS}txbxContent"
    del_tag = f"{_W_NS}del"
    move_from_tag = f"{_W_NS}moveFrom"
    omath_tag = f"{_M_NS}oMath"
    omath_para_tag = f"{_M_NS}oMathPara"
    t_tag = f"{_W_NS}t"
    tab_tag = f"{_W_NS}tab"
    br_tag = f"{_W_NS}br"
    cr_tag = f"{_W_NS}cr"

    def _walk(node) -> None:
        tag = node.tag
        if tag in (fallback_tag, txbx_tag, del_tag, move_from_tag):
            return
        if tag == alt_tag:
            # 优先读取首个产出内容的 mc:Choice，仅当所有 Choice 均无内容时才回退 mc:Fallback
            before_len = len(parts)
            for child in node:
                if child.tag == choice_tag:
                    _walk(child)
                    if len(parts) > before_len:
                        break
            if len(parts) == before_len:
                for child in node:
                    if child.tag == fallback_tag:
                        for sub in child:
                            _walk(sub)
            return
        if tag == omath_para_tag:
            expr = omml_to_latex(node)
            if expr:
                parts.append(f"$${expr}$$")
            return
        if tag == omath_tag:
            expr = omml_to_latex(node)
            if expr:
                parts.append(f"${expr}$")
            return
        if tag == t_tag:
            if node.text:
                parts.append(node.text)
            return
        if tag == tab_tag:
            parts.append("\t")
            return
        if tag == br_tag or tag == cr_tag:
            parts.append("\n")
            return
        for child in node:
            _walk(child)

    for child in p_elem:
        _walk(child)
    return "".join(parts)
