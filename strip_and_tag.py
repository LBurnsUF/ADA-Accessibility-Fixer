#!/usr/bin/env python3
"""
PDF structure stripping and clean rebuild from user-defined regions.

1. strip_structure() — removes all BDC/BMC/EMC, StructTreeRoot, StructParents
2. build_fresh_structure() — creates new structure tree from visual editor regions
3. apply_metadata_fixes() — title, lang, tabs, viewer prefs
"""
import os
import pikepdf


def strip_structure(pdf):
    """Remove all structure tagging, keeping metadata intact."""
    stripped_pages = stripped_ops = 0

    for page in pdf.pages:
        if '/StructParents' in page: del page['/StructParents']

        try:
            commands = pikepdf.parse_content_stream(page)
        except Exception:
            continue

        filtered = []
        count = 0
        for operands, operator in commands:
            op = str(operator)
            if op in ('BDC', 'BMC', 'EMC'):
                count += 1
                continue
            filtered.append((operands, operator))

        if count > 0:
            page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(filtered))
            stripped_pages += 1
            stripped_ops += count

        annots = page.get('/Annots')
        if annots:
            for a in annots:
                if '/StructParent' in a: del a['/StructParent']

    if '/StructTreeRoot' in pdf.Root: del pdf.Root['/StructTreeRoot']
    if '/MarkInfo' in pdf.Root: del pdf.Root['/MarkInfo']
    return stripped_pages, stripped_ops


def _patch_xmp_metadata(pdf, title=None):
    """Patch XMP metadata stream to add PDF/UA-1 identifier and title.

    Uses stdlib ElementTree for proper XML manipulation. Preserves xpacket
    wrapper and padding bytes so validators that check stream length are happy.
    Namespace declarations live on rdf:Description (not inline on elements),
    which Ally's stricter XMP parser requires.
    """
    import re as _re
    from xml.etree import ElementTree as ET

    NS = {
        'x': 'adobe:ns:meta/',
        'rdf': 'http://www.w3.org/1999/02/22-rdf-syntax-ns#',
        'dc': 'http://purl.org/dc/elements/1.1/',
        'pdfuaid': 'http://www.aiim.org/pdfua/ns/id/',
    }
    for prefix, uri in NS.items():
        ET.register_namespace(prefix, uri)

    meta_ref = pdf.Root.get('/Metadata')
    if meta_ref is None:
        xmp = (
            '<?xpacket begin="\xef\xbb\xbf" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
            '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
            '<rdf:Description rdf:about=""\n'
            '  xmlns:dc="http://purl.org/dc/elements/1.1/"\n'
            '  xmlns:pdfuaid="http://www.aiim.org/pdfua/ns/id/">\n'
        )
        if title:
            safe = title.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            xmp += f'<dc:title><rdf:Alt><rdf:li xml:lang="x-default">{safe}</rdf:li></rdf:Alt></dc:title>\n'
        xmp += '<pdfuaid:part>1</pdfuaid:part>\n'
        xmp += '</rdf:Description>\n</rdf:RDF>\n</x:xmpmeta>\n<?xpacket end="w"?>'
        stream = pdf.make_stream(xmp.encode('utf-8'))
        stream['/Type'] = pikepdf.Name('/Metadata')
        stream['/Subtype'] = pikepdf.Name('/XML')
        pdf.Root['/Metadata'] = stream
        return

    raw = bytes(meta_ref.read_bytes())
    xmp_str = raw.decode('utf-8', errors='replace')

    # Extract xpacket header, xmpmeta body, xpacket trailer (with padding)
    pkt_begin = _re.search(r'<\?xpacket\s+begin[^?]*\?>', xmp_str)
    pkt_end = _re.search(r'<\?xpacket\s+end[^?]*\?>', xmp_str)
    xmpmeta_match = _re.search(r'<x:xmpmeta[^>]*>.*</x:xmpmeta>', xmp_str, _re.DOTALL)

    if not xmpmeta_match:
        return

    header = xmp_str[:xmpmeta_match.start()] if pkt_begin else ''
    trailer_start = xmpmeta_match.end()
    trailer = xmp_str[trailer_start:] if pkt_end else ''

    # Parse the xmpmeta block
    root = ET.fromstring(xmpmeta_match.group(0))
    rdf = root.find('{%s}RDF' % NS['rdf'])
    if rdf is None:
        return

    desc = rdf.find('{%s}Description' % NS['rdf'])
    if desc is None:
        desc = ET.SubElement(rdf, '{%s}Description' % NS['rdf'])
        desc.set('{%s}about' % NS['rdf'], '')

    # Ensure pdfuaid namespace declared on Description (not inline on element)
    # ElementTree handles this via register_namespace above

    # Set pdfuaid:part = 1
    part_tag = '{%s}part' % NS['pdfuaid']
    part_el = desc.find(part_tag)
    if part_el is not None:
        part_el.text = '1'
        # Remove any inline namespace declaration attributes
        for attr in list(part_el.attrib):
            if 'pdfuaid' in attr:
                del part_el.attrib[attr]
    else:
        part_el = ET.SubElement(desc, part_tag)
        part_el.text = '1'

    # Set dc:title
    if title:
        title_tag = '{%s}title' % NS['dc']
        alt_tag = '{%s}Alt' % NS['rdf']
        li_tag = '{%s}li' % NS['rdf']

        title_el = desc.find(title_tag)
        if title_el is not None:
            desc.remove(title_el)

        title_el = ET.SubElement(desc, title_tag)
        alt_el = ET.SubElement(title_el, alt_tag)
        li_el = ET.SubElement(alt_el, li_tag)
        li_el.set('{http://www.w3.org/XML/1998/namespace}lang', 'x-default')
        li_el.text = title

    # Serialize back — ET.tostring produces the xmpmeta block
    inner = ET.tostring(root, encoding='unicode', xml_declaration=False)

    # Reassemble with original xpacket wrapper
    new_xmp = header + inner + '\n'

    # Preserve original stream length with whitespace padding before trailer
    # XMP spec: padding allows in-place edits without rewriting the PDF
    original_len = len(raw)
    new_bytes = new_xmp.encode('utf-8')
    if pkt_end:
        trailer_bytes = trailer.encode('utf-8')
        content_len = len(new_bytes) + len(trailer_bytes)
        if content_len < original_len:
            pad_needed = original_len - content_len
            new_bytes = new_bytes + (b' ' * pad_needed) + trailer_bytes
        else:
            new_bytes = new_bytes + trailer_bytes

    new_stream = pdf.make_stream(new_bytes)
    new_stream['/Type'] = pikepdf.Name('/Metadata')
    new_stream['/Subtype'] = pikepdf.Name('/XML')
    pdf.Root['/Metadata'] = new_stream


def apply_metadata_fixes(pdf, title=None, lang=None, filename=None):
    """Apply metadata/accessibility fixes independent of structure."""
    tabs = 0
    for p in pdf.pages:
        if str(p.get('/Tabs','')) != '/S': p['/Tabs'] = pikepdf.Name('/S'); tabs += 1
    doc_lang = lang or str(pdf.Root.get('/Lang', 'en'))
    # /Lang must be a text string, not a Name or byte string
    pdf.Root['/Lang'] = doc_lang
    resolved = title
    if not resolved:
        ex = pdf.docinfo.get('/Title')
        if ex: resolved = str(ex)
    if not resolved and filename:
        import re as _re
        resolved = os.path.splitext(os.path.basename(filename))[0]
        resolved = resolved.replace('_', ' ').replace('-', ' ')
        resolved = _re.sub(r'\s+', ' ', resolved).strip()
    if resolved:
        pdf.docinfo['/Title'] = resolved
    # Set XMP metadata: title + PDF/UA-1 identifier
    # We patch the raw XMP stream directly because pikepdf's open_metadata()
    # inserts pdfuaid with an inline namespace declaration that Ally rejects.
    _patch_xmp_metadata(pdf, resolved)
    if '/ViewerPreferences' not in pdf.Root: pdf.Root['/ViewerPreferences'] = pikepdf.Dictionary()
    pdf.Root['/ViewerPreferences']['/DisplayDocTitle'] = True
    return {'tabs_fixed': tabs, 'lang': doc_lang, 'title': resolved}


def build_fresh_structure(pdf, page_regions):
    """Build complete structure tree from scratch using user-defined regions."""
    from page_remediation import Region, tag_page_with_regions

    doc_elem = pdf.make_indirect(pikepdf.Dictionary({
        '/Type': pikepdf.Name('/StructElem'), '/S': pikepdf.Name('/Document'), '/K': pikepdf.Array([]),
    }))
    parent_tree = pdf.make_indirect(pikepdf.Dictionary({
        '/Type': pikepdf.Name('/NumberTree'), '/Nums': pikepdf.Array([]),
    }))
    struct_root = pdf.make_indirect(pikepdf.Dictionary({
        '/Type': pikepdf.Name('/StructTreeRoot'), '/K': doc_elem,
        '/ParentTree': parent_tree, '/ParentTreeNextKey': 0,
        '/RoleMap': pikepdf.Dictionary(),
    }))
    doc_elem['/P'] = struct_root
    pdf.Root['/StructTreeRoot'] = struct_root
    pdf.Root['/MarkInfo'] = pikepdf.Dictionary({'/Marked': True, '/Suspects': False})

    nums = parent_tree['/Nums']
    next_id = 0; total = 0

    for pi in range(len(pdf.pages)):
        if pi not in page_regions: continue
        result = page_regions[pi]
        # Support both (regions, leftover) and (regions, leftover, leftover_alt)
        if len(result) == 3:
            regions, leftover, leftover_alt = result
        else:
            regions, leftover = result
            leftover_alt = ''
        non_art = [r for r in regions if r.type != 'Artifact']

        if len(non_art) == 1 and leftover == 'artifact':
            count, next_id = _wrap_single(pdf, pdf.pages[pi], doc_elem, nums, next_id, non_art[0])
        elif not non_art and leftover == 'artifact':
            count, next_id = _wrap_artifact(pdf, pdf.pages[pi], nums, next_id)
        elif not non_art and leftover == 'figure':
            # Entire page as figure with user-provided alt text
            fig_region = Region(
                bbox_pdf=[0, 0, 800, 800],
                region_type='Figure',
                alt_text=leftover_alt or 'Page content'
            )
            count, next_id = _wrap_single(pdf, pdf.pages[pi], doc_elem, nums, next_id, fig_region)
        else:
            count, next_id = tag_page_with_regions(pdf, pdf.pages[pi], doc_elem, nums, next_id, regions, leftover)
        total += count

    # Wrap link annotations in /Link structure elements
    next_id = _wrap_link_annotations(pdf, doc_elem, nums, next_id)

    # Build bookmarks/outlines from heading structure elements
    _build_outlines_from_headings(pdf, doc_elem)

    parent_tree['/Nums'] = nums
    struct_root['/ParentTreeNextKey'] = next_id
    return total


def _wrap_link_annotations(pdf, doc_elem, parent_nums, next_id):
    """Wrap each /Link annotation in a /Link structure element."""
    for pi in range(len(pdf.pages)):
        page = pdf.pages[pi]
        annots = page.get('/Annots')
        if not annots:
            continue
        for annot in annots:
            if str(annot.get('/Subtype', '')) != '/Link':
                continue

            # Ensure /Contents is set (PDF/UA requires non-empty alt text)
            existing_contents = str(annot.get('/Contents', '')) if '/Contents' in annot else ''
            if not existing_contents.strip():
                # Use URI as fallback alt text
                alt = ''
                action = annot.get('/A')
                if action:
                    alt = str(action.get('/URI', ''))
                if not alt:
                    dest = annot.get('/Dest')
                    alt = str(dest) if dest else 'Link'
                annot['/Contents'] = pikepdf.String(alt)

            # Create /Link structure element
            link_elem = pdf.make_indirect(pikepdf.Dictionary({
                '/Type': pikepdf.Name('/StructElem'),
                '/S': pikepdf.Name('/Link'),
                '/P': doc_elem,
                '/K': pikepdf.Dictionary({
                    '/Type': pikepdf.Name('/OBJR'),
                    '/Obj': annot,
                    '/Pg': page.obj,
                }),
                '/Alt': annot['/Contents'],
            }))
            doc_elem['/K'].append(link_elem)
            annot['/StructParent'] = next_id
            parent_nums.append(next_id)
            parent_nums.append(link_elem)
            next_id += 1
    return next_id


def _build_outlines_from_headings(pdf, doc_elem):
    """Build document outlines (bookmarks) from heading structure elements."""
    import re as _re

    kids = doc_elem.get('/K')
    if not isinstance(kids, pikepdf.Array):
        return

    # Collect headings in order
    headings = []  # [(level, title, page_ref)]
    for kid in kids:
        if not isinstance(kid, pikepdf.Dictionary):
            continue
        s = str(kid.get('/S', ''))
        m = _re.match(r'^/H(\d)$', s)
        if not m:
            continue
        level = int(m.group(1))
        title = str(kid.get('/Alt', '')) if '/Alt' in kid else f'Heading {level}'
        pg = kid.get('/Pg')
        headings.append((level, title, pg))

    if not headings:
        return

    # Build hierarchical outline tree from heading levels
    outline_root = pdf.make_indirect(pikepdf.Dictionary({
        '/Type': pikepdf.Name('/Outlines'),
        '/Count': 0,
    }))

    def _make_item(title, pg, parent):
        item = pdf.make_indirect(pikepdf.Dictionary({
            '/Title': pikepdf.String(title),
            '/Parent': parent,
        }))
        if pg is not None:
            item['/Dest'] = pikepdf.Array([pg, pikepdf.Name('/Fit')])
        return item

    def _add_child(parent, child):
        """Append child to parent's child list, maintaining /First /Last /Prev /Next."""
        if '/First' not in parent:
            parent['/First'] = child
            parent['/Last'] = child
        else:
            prev = parent['/Last']
            prev['/Next'] = child
            child['/Prev'] = prev
            parent['/Last'] = child
        # Increment count
        parent['/Count'] = int(parent.get('/Count', 0)) + 1

    # Stack tracks the current ancestor at each level.
    # stack[0] = outline_root (virtual level 0)
    # stack[1] = most recent H1 item, stack[2] = most recent H2 under it, etc.
    stack = [outline_root]

    for level, title, pg in headings:
        item = _make_item(title, pg, outline_root)  # /Parent set properly below

        # Trim deeper levels so same-level headings become siblings
        while len(stack) > level:
            stack.pop()

        # Pad if needed (e.g. H6 appears before any H1-H5 exist)
        while len(stack) < level:
            stack.append(stack[-1])

        parent = stack[-1]
        item['/Parent'] = parent
        _add_child(parent, item)

        if len(stack) <= level:
            stack.append(item)
        else:
            stack[level] = item

    pdf.Root['/Outlines'] = outline_root


def _wrap_single(pdf, page, doc_elem, nums, next_id, region):
    """Wrap entire page as one structure element. Fast path."""
    try: commands = pikepdf.parse_content_stream(page)
    except Exception: return 0, next_id
    tag = {
        'Figure': '/Figure', 'Heading': f'/H{region.heading_level}',
    }.get(region.type, '/P')

    new = [([ pikepdf.Name(tag), pikepdf.Dictionary({'/MCID': 0}) ], pikepdf.Operator('BDC'))]
    new.extend(commands)
    new.append(([], pikepdf.Operator('EMC')))
    page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new))

    mb = page.get('/MediaBox', page.get('/CropBox'))
    bbox = [float(x) for x in mb] if mb else [0,0,612,792]
    elem = pdf.make_indirect(pikepdf.Dictionary({
        '/Type': pikepdf.Name('/StructElem'), '/S': pikepdf.Name(tag),
        '/P': doc_elem, '/K': 0, '/Pg': page.obj,
        '/A': pikepdf.Dictionary({'/O': pikepdf.Name('/Layout'), '/BBox': pikepdf.Array(bbox)}),
    }))
    if region.type == 'Figure' and region.alt_text: elem['/Alt'] = pikepdf.String(region.alt_text)
    elif region.type == 'Heading' and region.alt_text: elem['/Alt'] = pikepdf.String(region.alt_text)
    doc_elem['/K'].append(elem)
    page['/StructParents'] = next_id
    nums.append(next_id); nums.append(pikepdf.Array([elem])); next_id += 1
    return 1, next_id


def _wrap_artifact(pdf, page, nums, next_id):
    """Wrap entire page as artifact."""
    try: commands = pikepdf.parse_content_stream(page)
    except Exception: return 0, next_id
    new = [([pikepdf.Name('/Artifact')], pikepdf.Operator('BMC'))]
    new.extend(commands)
    new.append(([], pikepdf.Operator('EMC')))
    page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new))
    return 0, next_id


# ── PDF contrast fix ───────────────────────────────────────

def _srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

def _relative_luminance(r, g, b):
    return 0.2126 * _srgb_to_linear(r/255) + 0.7152 * _srgb_to_linear(g/255) + 0.0722 * _srgb_to_linear(b/255)

def _contrast_ratio(l1, l2):
    return (max(l1,l2) + 0.05) / (min(l1,l2) + 0.05)

def _adjust_color(fg, bg, target):
    """Darken or lighten fg (r,g,b 0-255) to meet target contrast against bg."""
    fg_l = _relative_luminance(*fg)
    bg_l = _relative_luminance(*bg)
    if _contrast_ratio(fg_l, bg_l) >= target:
        return fg
    darken = bg_l > 0.5
    lo, hi, best = 0.0, 1.0, fg
    for _ in range(30):
        mid = (lo + hi) / 2
        if darken:
            nr, ng, nb = fg[0]*mid, fg[1]*mid, fg[2]*mid
        else:
            nr = fg[0] + (255-fg[0])*(1-mid)
            ng = fg[1] + (255-fg[1])*(1-mid)
            nb = fg[2] + (255-fg[2])*(1-mid)
        nr, ng, nb = max(0,min(255,nr)), max(0,min(255,ng)), max(0,min(255,nb))
        lum = _relative_luminance(nr, ng, nb)
        if _contrast_ratio(lum, bg_l) >= target:
            best = (nr, ng, nb)
            lo = mid
        else:
            hi = mid
    return best


def fix_pdf_contrast(pdf, input_path, target_ratio=4.5):
    """Fix low-contrast text in PDF by sampling rendered backgrounds.

    For each page: render via PyMuPDF, parse content stream for text color
    and position, sample the rendered image for actual background color,
    adjust color operators that fail the contrast check.

    Returns total number of color operators adjusted.
    """
    try:
        import fitz
        from PIL import Image
    except ImportError:
        print("  Contrast fix requires PyMuPDF and Pillow")
        return 0

    # Suppress MuPDF warnings about missing structure tree (we stripped it)
    try:
        fitz.TOOLS.mupdf_warnings(reset=True)
    except Exception:
        pass

    fitz_doc = fitz.open(input_path)
    total_fixed = 0

    for pi in range(len(pdf.pages)):
        page = pdf.pages[pi]
        try:
            commands = pikepdf.parse_content_stream(page)
        except Exception:
            continue

        # Detect page background color by sampling rendered page edges
        fpage = fitz_doc[pi]
        pix = fpage.get_pixmap(matrix=fitz.Matrix(1, 1))
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        img_w, img_h = img.width, img.height

        # Sample corners and edges to find page background
        from collections import Counter
        edge_samples = []
        for x in [2, img_w//4, img_w//2, 3*img_w//4, img_w-3]:
            for y in [2, img_h-3]:
                edge_samples.append(img.getpixel((x, y)))
        for y in [2, img_h//4, img_h//2, 3*img_h//4, img_h-3]:
            for x in [2, img_w-3]:
                edge_samples.append(img.getpixel((x, y)))
        page_bg = Counter(edge_samples).most_common(1)[0][0]

        # Build new command list, inserting color corrections before text draws
        color_stack = [(0, 0, 0)]
        cur_color = (0, 0, 0)  # RGB 0-255
        cur_color_op = 'rg'    # last color operator type
        text_matrix = None
        in_text = False
        modified = False
        cur_font_size = 12
        new_commands = []

        for i, (ops, operator) in enumerate(commands):
            op = str(operator)

            if op == 'q':
                color_stack.append(cur_color)
            elif op == 'Q' and len(color_stack) > 1:
                cur_color = color_stack.pop()
            elif op == 'g' and len(ops) >= 1:
                g = max(0, min(1, float(ops[0])))
                cur_color = (int(g*255), int(g*255), int(g*255))
                cur_color_op = 'g'
            elif op == 'rg' and len(ops) >= 3:
                r, g, b = [max(0, min(1, float(x))) for x in ops[:3]]
                cur_color = (int(r*255), int(g*255), int(b*255))
                cur_color_op = 'rg'
            elif op == 'k' and len(ops) >= 4:
                c, m, y, k = [max(0, min(1, float(x))) for x in ops[:4]]
                cur_color = (int(255*(1-c)*(1-k)), int(255*(1-m)*(1-k)), int(255*(1-y)*(1-k)))
                cur_color_op = 'k'
            elif op in ('sc', 'scn'):
                if len(ops) >= 3:
                    try:
                        r, g, b = [max(0, min(1, float(x))) for x in ops[:3]]
                        cur_color = (int(r*255), int(g*255), int(b*255))
                        cur_color_op = op
                    except (ValueError, TypeError): pass
                elif len(ops) == 1:
                    try:
                        g = max(0, min(1, float(ops[0])))
                        cur_color = (int(g*255), int(g*255), int(g*255))
                        cur_color_op = op
                    except (ValueError, TypeError): pass
            elif op == 'BT':
                in_text = True; text_matrix = (1,0,0,1,0,0)
            elif op == 'ET':
                in_text = False; text_matrix = None
            elif op == 'Tf' and len(ops) >= 2:
                try: cur_font_size = abs(float(ops[1]))
                except (ValueError, TypeError): pass
            elif in_text and op == 'Tm' and len(ops) >= 6:
                text_matrix = tuple(float(x) for x in ops[:6])
            elif in_text and op in ('Td', 'TD') and len(ops) >= 2 and text_matrix:
                tx = text_matrix[4] + float(ops[0])
                ty = text_matrix[5] + float(ops[1])
                text_matrix = (*text_matrix[:4], tx, ty)

            # Check contrast at each text draw and insert corrected color before it
            if in_text and op in ('Tj', 'TJ', "'", '"') and text_matrix:
                fg_rgb = cur_color
                fg_l = _relative_luminance(*fg_rgb)
                bg_l = _relative_luminance(*page_bg)
                if _contrast_ratio(fg_l, bg_l) < target_ratio:
                    new_fg = _adjust_color(fg_rgb, page_bg, target_ratio)
                    nr, ng, nb = new_fg[0]/255, new_fg[1]/255, new_fg[2]/255
                    if cur_color_op == 'g':
                        new_commands.append(([round(nr, 4)], pikepdf.Operator('g')))
                    elif cur_color_op == 'k':
                        kk = 1 - max(nr, ng, nb)
                        cc = (1-nr-kk)/(1-kk) if kk < 1 else 0
                        mm = (1-ng-kk)/(1-kk) if kk < 1 else 0
                        yy = (1-nb-kk)/(1-kk) if kk < 1 else 0
                        new_commands.append(([round(cc,4),round(mm,4),round(yy,4),round(kk,4)], pikepdf.Operator('k')))
                    else:
                        new_commands.append(([round(nr,4),round(ng,4),round(nb,4)], pikepdf.Operator('rg')))
                    modified = True
                    total_fixed += 1

            new_commands.append((ops, operator))

        if modified:
            page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new_commands))

    fitz_doc.close()
    return total_fixed
