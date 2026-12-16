import re
from zipfile import ZipFile

import pdfplumber
import check_pd as core


SERVICE = {"СОДЕРЖАНИЕ", "СПИСОК ИСПОЛНИТЕЛЕЙ"}


def rows(tree):
    return [p for p in core.xp(tree, ".//w:p[w:pPr/w:pStyle]")
            if core.style(p) in ("13", "22")]


def drop_service_rows(source, target):
    removed = []
    with ZipFile(source) as archive:
        tree = core.read(archive, core.MAIN)
        for p in rows(tree):
            label = core.title(p)
            if not any(re.fullmatch(name + r"\s*\d*", label) for name in SERVICE):
                continue
            if core.xp(p, ".//w:highlight|.//w:shd|.//w:bookmarkStart|.//w:bookmarkEnd|.//w:drawing|.//w:commentRangeStart|.//w:commentRangeEnd|.//w:commentReference|.//w:sectPr|.//w:br"):
                continue
            following = p.getnext()
            if following is None or core.style(following) not in ("13", "22"):
                continue
            # The first cached entry may own the enclosing TOC field.
            field = []
            if core.xp(p, ".//w:instrText[starts-with(normalize-space(.), 'TOC ')]"):
                for child in list(p):
                    if child.tag != core.w("r"):
                        continue
                    field.append(child)
                    if core.xp(child, "./w:fldChar[@w:fldCharType='separate']"):
                        break
                if not field or not core.xp(field[-1], "./w:fldChar[@w:fldCharType='separate']"):
                    continue
            if not core.xp(p, ".//w:instrText[starts-with(normalize-space(.), 'PAGEREF ')]"):
                continue
            for index, child in enumerate(field, 1):
                following.insert(index, child)
            p.getparent().remove(p)
            removed.append(core.flat(label))
        if removed:
            for p in core.xp(tree, "./w:body/w:p"):
                if core.title(p) in SERVICE:
                    core.set_property(p, "outlineLvl", core.property_node("outlineLvl", 9))
            core.write_package(archive, target, {core.MAIN: core.serialize(tree)})
    return removed


def key(text):
    return re.sub(r"[^\w]", "", text, flags=re.UNICODE).casefold()


def restore_bookmarks(source, target):
    restored = []
    with ZipFile(source) as archive:
        tree = core.read(archive,core.MAIN)
        names = core.broken_link_names(tree)
        if not names:
            return restored
        titles = {}
        for p in core.xp(tree,"./w:body/w:p"):
            if core.style(p) in core.BODY_HEADS | {"Ctrl0","CtrlAltP"}:
                titles.setdefault(key(core.plain(p)),[]).append(p)
        proposals = {}
        for p in rows(tree):
            refs = set(re.findall(r"\bPAGEREF\s+([A-Za-z_][A-Za-z0-9_]*)",
                                  " ".join(core.xp(p,".//w:instrText/text()|.//w:fldSimple/@w:instr"))))
            refs.update(core.xp(p,".//w:hyperlink/@w:anchor"))
            refs = refs & names
            if len(refs) != 1:
                continue
            nodes = core.xp(p,".//w:t/text()")
            if not nodes or not nodes[-1].strip().isdigit():
                continue
            text = "".join(nodes[:-1])
            plain = key(text)
            numbered = re.sub(r"^\s*\d+(?:\.\d+)*[.)]?\s+", "", text)
            matches = titles.get(plain) or titles.get(key(numbered),[])
            proposal = proposals.setdefault(next(iter(refs)),set())
            # Record an unresolved use too, so another row cannot guess its target.
            proposal.update(matches if len(matches)==1 else [None])
        for name,candidates in proposals.items():
            if len(candidates)==1 and None not in candidates:
                core.add_paragraph_bookmark(tree,next(iter(candidates)),name)
                restored.append(name)
        if restored:
            core.write_package(archive,target,{core.MAIN:core.serialize(tree)})
    return restored


def page_numbers(source, pdf_path, target=None):
    """Update cached page numbers only with unique heading and footer matches."""
    with pdfplumber.open(pdf_path) as pdf:
        pages = []
        for page in pdf.pages:
            text = page.extract_text() or ""
            body = key(text)
            is_toc = len(re.findall(r"\.{5,}", text)) >= 2
            foot = [w["text"] for w in page.extract_words()
                    if w["x0"] > page.width * .88 and w["top"] > page.height * .86
                    and w["text"].isdecimal()]
            # A floating PAGE field may be rendered in the upper margin.
            # Accept only an isolated line continuing the verified sequence.
            if not foot and pages and len(pages[-1][2]) == 1:
                expected = str(int(next(iter(pages[-1][2]))) + 1)
                if expected in [line.strip() for line in text.splitlines()[:3]]:
                    foot = [w["text"] for w in page.extract_words()
                            if w["x0"] > page.width * .88 and w["top"] < page.height * .15
                            and w["text"] == expected]
            pages.append((body, is_toc, set(foot), [key(line) for line in text.splitlines()]))
    changed = 0
    unmatched = []
    with ZipFile(source) as archive:
        tree = core.read(archive, core.MAIN)
        bookmarks = {core.val(b, "name"): b.getparent() for b in core.xp(tree, ".//w:bookmarkStart")}
        for p in rows(tree):
            label = core.plain(p)
            if not label.strip():
                continue
            instructions = core.xp(p, ".//w:instrText/text()")
            ref = next((re.search(r"\bPAGEREF\s+(\w+)", ins) for ins in instructions if "PAGEREF" in ins), None)
            node = next(iter(core.xp(p, ".//w:t")[::-1]), None)
            heading = bookmarks.get(ref[1]) if ref else None
            if heading is None or node is None or not (node.text or "").strip().isdigit():
                unmatched.append(label[:90])
                continue
            while heading is not None and heading.tag != core.w("p"):
                heading = heading.getparent()
            query = key(core.plain(heading))[:100] if heading is not None else ""
            numbered = re.match(r"^\s*(\d+(?:\.\d+)*)\s+",label)
            visible = key(core.plain(heading)) if heading is not None else ""
            def matching_pages(query, appendix=False):
                if not query:
                    return []
                return [footer for _, is_toc, footer, lines in pages if not is_toc
                        and any("".join(lines[i:i+length]) == query
                                for i in range(len(lines)) for length in (1, 2, 3)
                                if not appendix or re.fullmatch(r"приложение[а-яёa-z0-9]{1,3}", lines[i]))]

            matches = matching_pages(key(numbered[1]) + visible) if numbered and visible else []
            if heading is not None and core.style(heading) in ("CtrlAltR", "CtrlAltT"):
                # The caption can be only a list number, or share its text with a heading.
                full_caption = key(label[:-len(node.text)])
                if full_caption.startswith(("рисунок", "таблица")):
                    matches = matching_pages(full_caption)
            if not matches and numbered and len(visible) > 100:
                # Match the entire numbered heading even when wrapped across many lines.
                full = key(numbered[1]) + visible
                matches = [footer for body, is_toc, footer, lines in pages
                           if not is_toc and full in body and any(
                               line.startswith(key(numbered[1])) and full.startswith(line)
                               for line in lines)]
            if not matches and heading is not None and core.style(heading) == "CtrlAltP":
                if re.match(r"приложение[а-яёa-z0-9]", visible):
                    # Prefer the cover heading near the top of the page over
                    # the same caption repeated inside the appendix register.
                    matches = [footer for _, is_toc, footer, lines in pages if not is_toc
                               and any("".join(lines[i:i+length]) == visible
                                       for i in range(min(3, len(lines))) for length in (1, 2, 3))]
                if not matches:
                    matches = matching_pages(visible, appendix=True)
            if not matches:
                matches = matching_pages(visible)
            if not matches and len(query) >= 12:
                matches = [footer for body, is_toc, footer, _ in pages
                           if not is_toc and query in body]
            if len(matches) != 1 or len(matches[0]) != 1:
                unmatched.append(label[:90])
                continue
            actual = next(iter(matches[0]))
            if actual != node.text.strip():
                node.text = actual
                changed += 1
        if changed and target:
            core.write_package(archive, target, {core.MAIN: core.serialize(tree)})
    return changed, unmatched
